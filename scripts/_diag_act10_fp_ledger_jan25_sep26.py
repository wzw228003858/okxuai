# -*- coding: utf-8 -*-
"""台账全周期：fade3 基线成交上核对 act10 形状误杀（最新规则）。

峰后前1小时不算近开仓；decide=+10h最后1m。只读/补 keep_trades，不改台账。
"""
from __future__ import annotations

import calendar
import csv
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_fade3_exit_monthly_jan25_sep26 import _ov as _fade3_ov  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_act10_fp_ledger_jan25_sep26.json"
TAG = "A_bj01_sm_slv06_fade3_tr"
# reuse jan25 diag if present
JAN25_DIAG = FLOW / "F_trades_A_bj01_sm_slv06_fade3_diag_jan25.json"

MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR = 3_600_000
MIN = 60_000
SLIP = 0.0015


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


MONTH_END = {lab: _month_end(lab) for lab in MONTHS}


def _ov() -> dict:
    ov = _fade3_ov()
    ov["keep_trades"] = True
    ov["act10_exit"] = False
    ov["soft_peak_mae_thr"] = 0.0
    return ov


def _csv_ok(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _trades_path(lab: str) -> Path:
    if lab == "jan25" and JAN25_DIAG.exists():
        return JAN25_DIAG
    return FLOW / f"F_trades_{TAG}_{lab}.json"


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 4)))


def _ensure_trades() -> None:
    ov = _ov()
    jobs = []
    for lab in MONTHS:
        tp = _trades_path(lab)
        if tp.exists() and lab == "jan25" and tp == JAN25_DIAG:
            continue
        if tp.exists() and _csv_ok(TAG, lab):
            continue
        # need run
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            pass  # keep existing partial daily if complete with trades
        if (FLOW / f"F_trades_{TAG}_{lab}.json").exists() and _csv_ok(TAG, lab):
            continue
        jobs.append((TAG, "A", lab, ov, "1m"))

    if not jobs:
        print("trades cached for all months", flush=True)
        return
    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} keep_trades fade3", flush=True)
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(str(r.get("error")))
                tp = FLOW / f"F_trades_{tag}_{lab}.json"
                if not tp.exists():
                    raise RuntimeError(f"no trades {tag}/{lab}")
                print(f"  OK {lab} trades={tp.name}", flush=True)
            except Exception as e:
                print(f"  FAIL {lab}: {e}", flush=True)
                raise


def _shape(ib: IntraBarResolver, t: dict) -> dict | None:
    entry_ts = int(t["entry_ts"])
    entry = float(t["entry_px"])
    inst = str(t["inst"])
    margin = float(t.get("margin") or 0)
    t0m = (entry_ts // MIN) * MIN
    decide = t0m + 10 * HOUR - MIN
    bars: list = []
    for href in range(t0m - HOUR, t0m + 11 * HOUR, HOUR):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        bars.extend(chunk)
    by = {int(float(r[0])): r for r in bars}
    t_pre = entry_ts - 60 * MIN
    launch = None
    for d in range(0, 3):
        r = by.get(t_pre - d * MIN)
        if r and float(r[1]) > 0:
            launch = float(r[1])
            break
    if not launch or decide not in by:
        return None
    peak = 0.0
    peak_ts = t0m
    reclaim = False
    near = False
    tt = t0m
    while tt < t0m + 10 * HOUR:
        r = by.get(tt)
        if r and tt + 59_999 >= entry_ts:
            h, c = float(r[2]), float(r[4])
            fav = h / entry - 1.0
            rc = c / entry - 1.0
            if fav > peak + 1e-15:
                peak, peak_ts, reclaim = fav, tt, False
            elif peak_ts > t0m and tt > peak_ts and rc >= peak - 1e-15:
                reclaim = True
            if (
                peak_ts > t0m
                and tt >= peak_ts + HOUR
                and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
            ):
                near = True
        tt += MIN
    dc = float(by[decide][4])
    drc = dc / entry - 1.0
    ok = (
        0.01 - 1e-15 <= peak < 0.02 - 1e-15
        and 0 <= (peak_ts - t0m) <= 2 * HOUR
        and near
        and dc <= launch * 1.002 + 1e-12
        and drc <= -0.02 + 1e-15
        and not reclaim
    )
    if not ok:
        return None
    ret = (1.0 + drc) * (1.0 - SLIP) - 1.0
    lev = 5.0
    notional = margin * lev
    b_ret = float(t.get("px_ret") or 0)
    b_pnl = float(t.get("pnl") or 0)
    fee_drag = (b_pnl - notional * b_ret) if notional > 0 else 0.0
    act_pnl = notional * ret + fee_drag
    return {
        "lab": None,
        "inst": inst,
        "entry_bj": t.get("entry_bj"),
        "exit_bj": t.get("exit_bj"),
        "base_reason": t.get("reason"),
        "base_pnl": round(b_pnl, 1),
        "act10_pnl": round(act_pnl, 1),
        "delta": round(act_pnl - b_pnl, 1),
        "hold_h": t.get("hold_h"),
        "win": b_pnl > 0,
    }


def main() -> None:
    _ensure_trades()
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False

    hits: list[dict] = []
    n_long10 = 0
    by_lab: dict[str, list] = {}
    for lab in MONTHS:
        tp = _trades_path(lab)
        if not tp.exists():
            print(f"MISSING trades {lab}", flush=True)
            continue
        trades = json.loads(tp.read_text(encoding="utf-8"))
        longs = [
            t
            for t in trades
            if str(t.get("side") or "") == "long"
            and float(t.get("hold_h") or 0) >= 10
        ]
        n_long10 += len(longs)
        lab_hits = []
        for t in longs:
            r = _shape(ib, t)
            if r:
                r["lab"] = lab
                lab_hits.append(r)
                hits.append(r)
        by_lab[lab] = lab_hits
        print(f"  {lab} long10={len(longs)} act10_shape={len(lab_hits)}", flush=True)

    wins = [h for h in hits if h["win"]]
    loses = [h for h in hits if not h["win"]]
    out = {
        "note": (
            "act10 最新规则对台账 fade3 基线成交：峰后前1h不算近开仓；"
            "+10h判定。误杀=基线赢单(pnl>0)被形状命中。"
        ),
        "n_long_hold10": n_long10,
        "n_shape_hits": len(hits),
        "false_kill_winners": len(wins),
        "winner_hits": wins,
        "loser_hits": sorted(loses, key=lambda x: x["base_pnl"]),
        "sum_base_pnl": round(sum(h["base_pnl"] for h in hits), 1),
        "sum_act10_pnl": round(sum(h["act10_pnl"] for h in hits), 1),
        "sum_delta": round(sum(h["delta"] for h in hits), 1),
        "by_lab_n": {lab: len(by_lab.get(lab) or []) for lab in MONTHS},
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"hits={len(hits)} false_kill_winners={len(wins)} "
        f"sum_d={out['sum_delta']} OUT={OUT}",
        flush=True,
    )
    if wins:
        for h in wins:
            print(
                f"  WIN_CUT {h['lab']} {h['entry_bj']} {h['inst']} "
                f"{h['base_reason']} {h['base_pnl']} -> {h['act10_pnl']}",
                flush=True,
            )
    for h in sorted(loses, key=lambda x: x["base_pnl"])[:12]:
        print(
            f"  LOSE {h['lab']} {h['entry_bj']} {h['inst']} "
            f"{h['base_reason']} {h['base_pnl']} -> {h['act10_pnl']} d={h['delta']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
