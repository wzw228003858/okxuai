# -*- coding: utf-8 -*-
"""用已有 F_trades_A_bj01_sm_slv06_ake_* 筛 act10 形状误杀（不重跑 BT）。

台账月 jan25–sep26；成交源=sleeve06 ake 全窗 keep_trades（入场与现 fade3 同栈，
出场栈较旧，只用来筛 hold>=10h 腿上的形状/误杀）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_act10_fp_ake_trades_jan25_sep26.json"
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR = 3_600_000
MIN = 60_000
SLIP = 0.0015


def _shape(ib: IntraBarResolver, t: dict, lab: str) -> dict | None:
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
    notional = margin * 5.0
    b_ret = float(t.get("px_ret") or 0)
    b_pnl = float(t.get("pnl") or 0)
    fee_drag = (b_pnl - notional * b_ret) if notional > 0 else 0.0
    act_pnl = notional * ret + fee_drag
    return {
        "lab": lab,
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
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False

    hits: list[dict] = []
    n_long10 = 0
    missing: list[str] = []
    by_lab_n: dict[str, int] = {}
    for lab in MONTHS:
        tp = FLOW / f"F_trades_A_bj01_sm_slv06_ake_{lab}.json"
        if not tp.exists():
            missing.append(lab)
            print(f"MISSING {tp.name}", flush=True)
            continue
        trades = json.loads(tp.read_text(encoding="utf-8"))
        longs = [
            t
            for t in trades
            if str(t.get("side") or "") == "long" and float(t.get("hold_h") or 0) >= 10
        ]
        n_long10 += len(longs)
        n_hit = 0
        for t in longs:
            r = _shape(ib, t, lab)
            if r:
                hits.append(r)
                n_hit += 1
        by_lab_n[lab] = n_hit
        print(f"  {lab} long10={len(longs)} shape={n_hit}", flush=True)

    wins = [h for h in hits if h["win"]]
    loses = [h for h in hits if not h["win"]]
    out = {
        "note": (
            "成交源 F_trades_A_bj01_sm_slv06_ake_*（已有全窗）；"
            "act10 最新规则形状筛 hold>=10h 多单。误杀=基线 pnl>0。"
        ),
        "missing_months": missing,
        "n_long_hold10": n_long10,
        "n_shape_hits": len(hits),
        "false_kill_winners": len(wins),
        "winner_hits": wins,
        "loser_hits": sorted(loses, key=lambda x: x["base_pnl"]),
        "sum_base_pnl": round(sum(h["base_pnl"] for h in hits), 1),
        "sum_act10_pnl": round(sum(h["act10_pnl"] for h in hits), 1),
        "sum_delta": round(sum(h["delta"] for h in hits), 1),
        "by_lab_n": by_lab_n,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"hits={len(hits)} false_kill_winners={len(wins)} "
        f"sum_d={out['sum_delta']} OUT={OUT}",
        flush=True,
    )
    for h in wins:
        print(
            f"  WIN_CUT {h['lab']} {h['entry_bj']} {h['inst']} "
            f"{h['base_reason']} {h['base_pnl']} -> {h['act10_pnl']} d={h['delta']}",
            flush=True,
        )
    for h in sorted(loses, key=lambda x: x["delta"])[:15]:
        print(
            f"  LOSE {h['lab']} {h['entry_bj']} {h['inst']} "
            f"{h['base_reason']} {h['base_pnl']} -> {h['act10_pnl']} d={h['delta']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
