#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1y backtest closest to current live production board crush."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

OUT = ROOT / "runs" / "retest_live_prod_1y.json"
EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
GATES = la.GATES


def simulate(legs: list[dict], *, eq0: float, lever: float) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    wins = n_sess = n_sl = 0
    curve: list[dict] = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100)
        curve.append(
            {
                "day": day,
                "hour": grp[0].get("bj_hour"),
                "eq": round(eq, 2),
                "pnl": round(pnl, 2),
                "n": len(grp),
            }
        )
        if eq <= 0:
            blew = True
            blew_day = day
            eq = 0.0
            break
    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / n_sess * 100, 1) if n_sess else 0,
        "n_sessions": n_sess,
        "n_sl": n_sl,
        "range": f"{curve[0]['day']}->{curve[-1]['day']}" if curve else "-",
        "peak_eq": round(peak, 2),
        "curve_tail": curve[-12:],
    }


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    legs: list[dict] = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, GATES))
    print(f"legs={len(legs)} days={len({x['day'] for x in legs})}", flush=True)

    days_sorted = sorted({x["day"] for x in legs})
    keep = set(days_sorted[-365:] if len(days_sorted) > 365 else days_sorted)
    wlegs = [x for x in legs if x["day"] in keep]

    last_ts = max(x["ts"] for x in legs)
    cut = last_ts - 365 * 24 * 3600 * 1000
    cal = [x for x in legs if x["ts"] >= cut]

    full = simulate(legs, eq0=EQ0, lever=LEVER)
    y1 = simulate(wlegs, eq0=EQ0, lever=LEVER)
    y1_cal = simulate(cal, eq0=EQ0, lever=LEVER)

    # also shorter windows for context
    windows = {}
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m")):
        dkeep = set(days_sorted[-n:] if len(days_sorted) > n else days_sorted)
        windows[lab] = simulate([x for x in legs if x["day"] in dkeep], eq0=EQ0, lever=LEVER)

    report = {
        "name": "live_prod_1y_parity",
        "parity": {
            "hours": [0, 1],
            "hold": "next_same_hour_~24h_overlap",
            "pick": "raw_top3_then_filter",
            "sl": SL,
            "lever": LEVER,
            "sizing": "equity*0.95/2 / n_legs",
            "fee_rt": FEE * 2,
            "funding": False,
            "rank": "build_snaps close/close (entry-hour look-ahead remains)",
            "vol": "summed 1H quote (live uses ticker volCcy24h)",
        },
        "gates": GATES,
        "full_sample": full,
        "last_365_trading_days": y1,
        "last_365_calendar_days": {
            **y1_cal,
            "n_legs": len(cal),
            "n_days": len({x["day"] for x in cal}),
        },
        "shorter_windows": windows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 现网贴近实盘 · 5x · 权益÷2窗 ===", flush=True)
    for lab, r in [("1m", windows["1m"]), ("3m", windows["3m"]), ("6m", windows["6m"])]:
        print(
            f"{lab:>4} pnl={r['pnl']:10.1f} end={r['equity_end']:10.1f} "
            f"dd={r['dd']:6.2f}% min={r['min_eq']:8.1f} blew={r['blew']} {r['range']}",
            flush=True,
        )
    print(
        f"{'1yT':>4} pnl={y1['pnl']:10.1f} end={y1['equity_end']:10.1f} "
        f"dd={y1['dd']:6.2f}% min={y1['min_eq']:8.1f} blew={y1['blew']} "
        f"sl_hits={y1['n_sl']} peak={y1['peak_eq']} {y1['range']}",
        flush=True,
    )
    print(
        f"{'1yC':>4} pnl={y1_cal['pnl']:10.1f} end={y1_cal['equity_end']:10.1f} "
        f"dd={y1_cal['dd']:6.2f}% min={y1_cal['min_eq']:8.1f} blew={y1_cal['blew']} "
        f"{y1_cal['range']}",
        flush=True,
    )
    print(
        f"{'full':>4} pnl={full['pnl']:10.1f} end={full['equity_end']:10.1f} "
        f"dd={full['dd']:6.2f}% min={full['min_eq']:8.1f} blew={full['blew']} {full['range']}",
        flush=True,
    )
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
