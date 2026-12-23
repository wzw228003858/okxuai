#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F dual-hour crush: recent ~90d backtest. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

OUT = ROOT / "runs" / "retest_F_90d.json"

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

    print("F both-hours | last 90 calendar trade-days | 2x/500U", flush=True)
    print(f"{'sl':>6} {'n':>4} {'pnl':>8} {'dd':>6} {'win':>6} {'min_eq':>7} blew  range", flush=True)

    out = {
        "live": False,
        "name": "F_both_hours_abs30_allowUp",
        "gates": GATES,
        "top_n": 3,
        "lever": 2.0,
        "equity0": 500.0,
        "variants": [],
    }

    for sl in (None, 0.03, 0.05, 0.08, 0.10, 0.12):
        days = d.day_pnls(legs, GATES, 3, 2.0, sl=sl, mode="calendar")
        w90 = days[-90:] if len(days) > 90 else days
        w60 = days[-60:] if len(days) > 60 else days
        w30 = days[-30:] if len(days) > 30 else days
        r90 = d.run_path(w90)
        r60 = d.run_path(w60)
        r30 = d.run_path(w30)
        sls = "none" if sl is None else f"{int(sl * 100)}%"
        rng = f"{w90[0]['day']} -> {w90[-1]['day']}" if w90 else "-"
        print(
            f"{sls:>6} {r90['n']:4d} {r90['pnl']:8.1f} {r90['dd']:6.2f} "
            f"{r90['win']:6.1f} {r90['min_eq']:7.1f} {str(r90['blew']):5s} {rng}",
            flush=True,
        )
        out["variants"].append(
            {
                "sl": sl,
                "range": rng,
                "30d": r30,
                "60d": r60,
                "90d": r90,
                "n_sl_hits_90d": sum(x.get("n_sl", 0) for x in w90),
            }
        )

    def segs(days_all, sl_label, sl):
        days = d.day_pnls(legs, GATES, 3, 2.0, sl=sl, mode="calendar")
        w = days[-90:] if len(days) > 90 else days
        print(f"\n{sl_label} 30d segments (recent -> older):", flush=True)
        rows = []
        for s in range(3):
            lo, hi = s * 30, (s + 1) * 30
            if hi > len(w):
                break
            chunk = w[-hi:] if lo == 0 else w[-hi:-lo]
            rr = d.run_path(chunk)
            print(
                f"  seg{s+1} {chunk[0]['day']}->{chunk[-1]['day']} "
                f"pnl={rr['pnl']:.1f} dd={rr['dd']:.1f} win={rr['win']:.1f}",
                flush=True,
            )
            rows.append({"seg": s + 1, "range": f"{chunk[0]['day']}->{chunk[-1]['day']}", **rr})
        return rows

    out["segments_no_sl"] = segs(None, "no-SL", None)
    out["segments_sl10"] = segs(None, "SL10%", 0.10)

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
