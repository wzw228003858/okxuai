#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [0, 1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}


def main() -> int:
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=3))
    days = d.day_pnls(legs, GATES, 3, 2.0, sl=0.10, mode="calendar")
    w = days[-30:]

    print("worst account-days in last 30d:")
    for x in sorted(w, key=lambda z: z["day_pnl"])[:6]:
        print(
            f"  {x['day']} pnl={x['day_pnl']:.1f} n_sl={x.get('n_sl')} "
            f"sessions={x.get('n_sessions')} mae_max={x.get('mae_max', 0)*100:.1f}%"
        )

    eq = 500.0
    peak = eq
    max_dd = 0.0
    peak_day = w[0]["day"]
    trough_day = w[0]["day"]
    peak_at = peak
    trough_eq = eq
    print("\nequity path (highlight when DD updates):")
    for x in w:
        eq += x["day_pnl"]
        if eq > peak:
            peak = eq
            peak_day = x["day"]
        dd = (peak - eq) / peak * 100 if peak else 0
        mark = ""
        if dd >= max_dd - 1e-9 and dd > 0:
            max_dd = dd
            trough_day = x["day"]
            trough_eq = eq
            peak_at = peak
            mark = "  <-- maxDD"
        if x["day_pnl"] < -30 or mark:
            print(
                f"  {x['day']} eq={eq:.1f} day={x['day_pnl']:+.1f} "
                f"peak={peak:.1f} dd={dd:.1f}%{mark}"
            )

    print(
        f"\nmaxDD={max_dd:.2f}%  peak={peak_at:.1f} @{peak_day} -> "
        f"trough={trough_eq:.1f} @{trough_day}  drop={peak_at - trough_eq:.1f}U"
    )
    print("\nwhy SL10% != DD10%:")
    print("  - SL = per-leg PRICE move 10%")
    print("  - @2x: one leg SL ≈ -20% of that leg margin")
    print("  - 3 legs equal margin: all SL same day ≈ -20% of 500U ≈ -100U")
    print("  - dual BJ hours can stack 2 sessions into one calendar day")
    print("  - DD = peak-to-trough over many days, not one trade cap")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
