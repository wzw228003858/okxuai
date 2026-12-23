#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""min_abs_ret sweep · same window as prior last1y sweep · live+first3m+intrabar.

Window fixed: 2025-08-21 → 2026-08-21 (同窗 as live_minabs_sweep_last1y_eq3000).
Live pack: F_sl10 compound eq*0.95/8, displace ON, last-8m, day melt 17%,
consec SL 3→12h flat, SL cool 1h, hold18, max_abs=30%.
PLUS entry_block_first_sec=180 (停3分钟) + IntraBarResolver drill.
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "1500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "16")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 3000)
# Same thresholds as prior sweep
THRS = tuple(
    float(x) / 100.0
    for x in (os.environ.get("BT_MINABS_SWEEP") or "3,5,6,7,8,9,10,12,15,20").split(",")
    if str(x).strip()
)
# Window: BT_WIN=YYYY-MM (month) or default same as prior last1y sweep
_WIN = (os.environ.get("BT_WIN") or "").strip()
if _WIN.count("-") == 1:
    _y, _m = [int(x) for x in _WIN.split("-", 1)]
    T0 = datetime(_y, _m, 1, 0, 0, tzinfo=BJ)
    if _m == 12:
        T1 = datetime(_y + 1, 1, 1, 0, 0, tzinfo=BJ)
    else:
        T1 = datetime(_y, _m + 1, 1, 0, 0, tzinfo=BJ)
    _tag_win = f"{_y}{_m:02d}"
else:
    # Fixed same window as live_minabs_sweep_last1y_eq3000.json
    T0 = datetime(2025, 8, 21, 0, 0, tzinfo=BJ)
    T1 = datetime(2026, 8, 22, 0, 0, tzinfo=BJ)  # exclusive end → through 2026-08-21
    _tag_win = "20250821_20260821"

FLOW = ROOT / "runs" / "bt_flows"
TAG = f"live_minabs_sweep_first3m_{_tag_win}_eq{int(round(EQ0))}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
CSV = FLOW / f"{TAG}.csv"

_WORKER: dict = {}


def _init(span0_ms: int, span1_ms: int) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, span0_ms - bt.DAY_MS, span1_ms)
    stamps_all = ob._all_hour_stamps(maps)
    stamps = [t for t in stamps_all if span0_ms <= t < span1_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=span0_ms, http_workers=1)
    ib.drop_cache_daily = True
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _job(min_abs: float) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    if len(stamps) < 24:
        return {"ok": False, "min_abs_ret": min_abs, "error": "too_few_stamps"}
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    bt.GATES["min_abs_ret"] = float(min_abs)
    bt.GATES["max_abs_ret"] = 0.30
    pct = int(round(min_abs * 100))
    name = f"minabs{pct:02d}"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(f"[{name}] start hours={len(stamps)}", flush=True)
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_first_sec=180,
        entry_block_last_sec=480,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
        poll_sec=30.0,
        eod_flat=True,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    slim = {
        "ok": True,
        "min_abs_ret": float(min_abs),
        "min_abs_pct": round(float(min_abs) * 100, 1),
        "label": f">={pct}%~<30%",
        "live_baseline": abs(float(min_abs) - 0.05) < 1e-9,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_skip_displace": r.get("n_skip_displace"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "daily_csv": str(daily),
    }
    print(
        f"[{name}] done pnl={slim['pnl']} dd={slim['dd']} ent={slim['n_enter']}",
        flush=True,
    )
    return slim


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    span0 = int(T0.timestamp() * 1000)
    span1 = int(T1.timestamp() * 1000)
    rng = f"{T0:%Y-%m-%d}→{(T1 - timedelta(days=1)):%Y-%m-%d}"

    jobs = sorted(set(THRS))
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(6, cpu - 2)), len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} eq0={EQ0} "
        f"thrs%={[round(x * 100, 1) for x in jobs]}",
        flush=True,
    )
    print(
        "parity: F_sl10 live + first3m + last8m + displace + melt17 + consecSL; "
        "intrabar drill; max_abs=30%; FIXED window (同窗 prior sweep); compound",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(span0, span1)
    ) as ex:
        futs = {ex.submit(_job, m): m for m in jobs}
        for fut in as_completed(futs):
            m = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                row = {"ok": False, "min_abs_ret": m, "error": repr(e)}
            rows.append(row)

    rows.sort(key=lambda x: float(x.get("min_abs_ret") or 0))
    ok_rows = [r for r in rows if r.get("ok")]
    best = (
        max(ok_rows, key=lambda x: float(x.get("pnl") or -1e18)) if ok_rows else None
    )
    live5 = next((r for r in ok_rows if r.get("live_baseline")), None)

    report = {
        "tag": TAG,
        "equity0": EQ0,
        "range": rng,
        "sweep": "min_abs_ret",
        "max_abs_ret": 0.30,
        "entry_block_first_sec": 180,
        "entry_block_last_sec": 480,
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "compound eq*0.95/8",
                "displace ON",
                "first3m + last8m",
                "melt17 consecSL3→12hflat",
                "intrabar dual-touch",
                "same window 2025-08-21→2026-08-21",
            ],
            "approx": ["no hist ticker Top250 snapshot"],
        },
        "variants": rows,
        "best_by_pnl": (
            {
                "min_abs_pct": best["min_abs_pct"],
                "pnl": best["pnl"],
                "equity_end": best["equity_end"],
                "dd": best["dd"],
                "n_enter": best["n_enter"],
            }
            if best
            else None
        ),
        "vs_live5": (
            {
                "dPnl": round(
                    float(best["pnl"]) - float(live5["pnl"]), 2
                ),
                "best_pct": best["min_abs_pct"],
                "live5_pnl": live5["pnl"],
            }
            if best and live5
            else None
        ),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    cols = [
        "min_abs_pct",
        "pnl",
        "equity_end",
        "ret_pct",
        "dd",
        "n_enter",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "win_exit_pct",
        "blew",
        "live_baseline",
    ]
    with CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in ok_rows:
            w.writerow({k: r.get(k) for k in cols})

    lines = [
        f"=== {TAG} ===",
        f"range={rng} eq0={EQ0} first3m+intrabar+live pack max_abs=30%",
        f"{'min%':>6} {'pnl':>12} {'end':>12} {'ret%':>10} {'dd':>7} "
        f"{'ent':>6} {'tp':>5} {'sl':>5} {'mh':>4}",
    ]
    for r in ok_rows:
        mark = ""
        if best and r["min_abs_pct"] == best["min_abs_pct"]:
            mark += " <<"
        if r.get("live_baseline"):
            mark += " [live5%]"
        lines.append(
            f"{r['min_abs_pct']:5.0f}% {float(r['pnl'] or 0):+12.1f} "
            f"{float(r['equity_end'] or 0):12.1f} {float(r['ret_pct'] or 0):10.1f} "
            f"{float(r['dd'] or 0):7.1f} {int(r['n_enter'] or 0):6d} "
            f"{int(r['n_tp'] or 0):5d} {int(r['n_sl'] or 0):5d} "
            f"{int(r['n_maxhold'] or 0):4d}{mark}"
        )
    if best:
        lines += [
            "",
            f"BEST pnl: >={best['min_abs_pct']}%~<30%  "
            f"pnl={best['pnl']} end={best['equity_end']} dd={best['dd']}",
        ]
    if live5:
        lines.append(
            f"live5% pnl={live5['pnl']} end={live5['equity_end']} "
            f"ent={live5['n_enter']}"
        )
    lines += [f"csv={CSV}", f"json={OUT}"]
    text = "\n".join(lines)
    TXT.write_text(text + "\n", encoding="utf-8")
    print(text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
