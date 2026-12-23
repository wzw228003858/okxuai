#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Locate min-equity sessions in live-parity board-crush backtests."""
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

EQ0 = 500.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
OUT = ROOT / "runs" / "retest_equity_mins.json"


def simulate(legs, *, eq0: float, lever: float) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    peak_at = None
    max_dd = 0.0
    dd_at = None
    min_eq = eq
    min_at = None
    blew = False
    blew_day = None
    wins = n_sess = n_sl = 0
    curve: list[dict] = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = grp[0].get("bj_hour")
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        n_sl_sess = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl_sess += int(reason == "sl")
            n_sl += int(reason == "sl")
        eq_before = eq
        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        if eq > peak:
            peak = eq
            peak_at = {"day": day, "hour": hour, "eq": round(eq, 2)}
        if eq < min_eq:
            min_eq = eq
            min_at = {
                "day": day,
                "hour": hour,
                "eq": round(eq, 2),
                "pnl": round(pnl, 2),
                "eq_before": round(eq_before, 2),
                "n": len(grp),
                "n_sl": n_sl_sess,
            }
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        if dd > max_dd:
            max_dd = dd
            dd_at = {
                "day": day,
                "hour": hour,
                "eq": round(eq, 2),
                "peak": round(peak, 2),
                "dd_pct": round(dd, 2),
                "pnl": round(pnl, 2),
            }
        curve.append(
            {
                "day": day,
                "hour": hour,
                "eq": round(eq, 2),
                "pnl": round(pnl, 2),
                "n": len(grp),
                "n_sl": n_sl_sess,
            }
        )
        if eq <= 0:
            blew = True
            blew_day = day
            eq = 0.0
            break

    # top 8 lowest equity points (dedupe by day+hour already unique)
    lows = sorted(curve, key=lambda r: r["eq"])[:8]
    # worst session pnls
    worst = sorted(curve, key=lambda r: r["pnl"])[:8]
    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "min_at": min_at,
        "peak_eq": round(peak, 2),
        "peak_at": peak_at,
        "max_dd_at": dd_at,
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / n_sess * 100, 1) if n_sess else 0,
        "n_sessions": n_sess,
        "n_sl": n_sl,
        "range": f"{curve[0]['day']}->{curve[-1]['day']}" if curve else "-",
        "lowest_sessions": lows,
        "worst_session_pnl": worst,
    }


def window_legs(legs, n_days: int | None):
    days_sorted = sorted({x["day"] for x in legs})
    if n_days is None:
        return legs
    keep = set(days_sorted[-n_days:] if len(days_sorted) > n_days else days_sorted)
    return [x for x in legs if x["day"] in keep]


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    legs: list[dict] = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    report: dict = {
        "name": "live_parity_equity_mins",
        "sizing": "equity*0.95/2 / n_legs",
        "sl": SL,
        "eq0": EQ0,
        "by_lever": {},
    }

    for lev in (5.0, 10.0):
        block = {}
        print(f"\n=== {lev:.0f}x ===", flush=True)
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            r = simulate(window_legs(legs, n), eq0=EQ0, lever=lev)
            block[lab] = r
            m = r["min_at"] or {}
            dd = r["max_dd_at"] or {}
            print(
                f"{lab:>4} end={r['equity_end']:10.1f} min={r['min_eq']:8.1f} "
                f"@ {m.get('day')} H{m.get('hour')} "
                f"(sess_pnl={m.get('pnl')}, before={m.get('eq_before')}) "
                f"| maxDD {r['dd']}% @ {dd.get('day')} H{dd.get('hour')} "
                f"eq={dd.get('eq')} from_peak={dd.get('peak')}",
                flush=True,
            )
            print("      lowest:", flush=True)
            for x in r["lowest_sessions"][:5]:
                print(
                    f"        {x['day']} H{x['hour']} eq={x['eq']} "
                    f"pnl={x['pnl']} sl={x['n_sl']}/{x['n']}",
                    flush=True,
                )
        report["by_lever"][str(lev)] = block

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
