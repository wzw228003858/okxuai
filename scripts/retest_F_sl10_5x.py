#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F dual-hour SL10% @5x vs 2x — 30/90/180d. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

OUT = ROOT / "runs" / "retest_F_sl10_5x.json"
GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [0, 1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}
SL = 0.10


def main() -> int:
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=3))

    report = {"live": False, "sl": SL, "gates": GATES, "by_lever": {}}
    print(f"{'lev':>4} {'win':>4} {'pnl':>8} {'dd':>6} {'win%':>6} {'min':>7} blew  range", flush=True)
    for lev in (2.0, 5.0):
        days = d.day_pnls(legs, GATES, 3, lev, sl=SL, mode="calendar")
        block = {}
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            w = days[-n:] if len(days) > n else days
            r = d.run_path(w)
            rng = f"{w[0]['day']}->{w[-1]['day']}" if w else "-"
            block[lab] = {**r, "range": rng}
            print(
                f"{lev:>3.0f}x {lab:>4} {r['pnl']:8.1f} {r['dd']:6.2f} {r['win']:6.1f} "
                f"{r['min_eq']:7.1f} {str(r['blew']):5s} {rng}",
                flush=True,
            )
        report["by_lever"][str(lev)] = block
        print(flush=True)

    # rough: one-day all-SL impact
    print("note: SL=10% price @5x ≈ -50% of each leg margin; 3 legs same day ≈ -50% account if all SL", flush=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
