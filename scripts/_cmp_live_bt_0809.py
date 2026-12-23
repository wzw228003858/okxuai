#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare 2026-08-09 live picks vs backtest same-day path."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

DAY = "2026-08-09"
SL = 0.10
LEVER = 5.0
FEE = 0.0005


def main() -> int:
    panel = d.load_panel()
    print(f"=== Backtest board {DAY} (live gates, SL10%, path to next same hour) ===\n")
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs = [x for x in la.legs_topn_then_filter(snaps, h, 3, la.GATES) if x["day"] == DAY]
        print(f"--- H{h:02d} picks n={len(legs)} ---")
        if not legs:
            print("  (no legs)")
            continue
        # equal-margin session pnl at fixed equity for comparison unit
        # live used varying equity; report price-ret and SL first
        sess_rets = []
        for x in legs:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret_c = max(-0.25, min(0.25, ret))
            bounce = float(x["h"]) / float(x["o"]) - 1.0
            print(
                f"  {x['inst']:18s} rank={float(x['rank_ret'])*100:+.2f}% "
                f"o={float(x['o']):.6g} h={float(x['h']):.6g} l={float(x['l']):.6g} c={float(x['c']):.6g} "
                f"exit={reason} ret={ret_c*100:+.2f}% bounce={bounce*100:+.2f}% vol={float(x['vol']):.0f}"
            )
            sess_rets.append(ret_c)
        # sizing scenarios
        for eq_label, eq in (("eq100", 100.0), ("eq520", 520.0), ("eq500", 500.0)):
            budget = eq * 0.95 / 2
            margin = budget / len(legs)
            pnl = 0.0
            for ret in sess_rets:
                notional = margin * LEVER
                pnl += notional * ret - notional * FEE * 2
            print(f"  paper PnL @ {eq_label} (budget={budget:.1f}/3): {pnl:+.2f}U")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
