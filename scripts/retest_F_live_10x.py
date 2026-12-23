#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-rule backtest: equity*0.95 split across 2 BJ windows, SL10%, 5x vs 10x."""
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

OUT = ROOT / "runs" / "retest_F_live_10x.json"
EQ0 = 500.0
SL = 0.10
FRAC = 0.95
N_WIN = 2  # BJ 00 + 01
FEE = 0.0005


def simulate(legs, *, eq0: float, lever: float) -> dict:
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
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            break
        if eq < 50 or not grp:
            continue
        # live: equity*0.95 / n_windows / n_legs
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
        if eq <= 0:
            blew = True
            blew_day = day
            eq = 0.0
            break
    return {
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "equity_end": round(eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / n_sess * 100, 1) if n_sess else 0,
        "n_sessions": n_sess,
        "n_sl": n_sl,
    }


def window(legs, n_days: int, **kw) -> dict:
    days_sorted = sorted({x["day"] for x in legs})
    keep = set(days_sorted[-n_days:] if len(days_sorted) > n_days else days_sorted)
    wlegs = [x for x in legs if x["day"] in keep]
    r = simulate(wlegs, **kw)
    r["range"] = (
        f"{min(x['day'] for x in wlegs)}->{max(x['day'] for x in wlegs)}" if wlegs else "-"
    )
    return r


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    report = {
        "name": "F_live_equity_split_2win_sl10",
        "sizing": "session_budget = equity*0.95/2 ; leg = budget/n_legs",
        "hold": "same-hour ~24h, H00+H01 overlap",
        "eq0": EQ0,
        "sl": SL,
        "by_lever": {},
    }

    print(
        f"{'lev':>4} {'win':>4} {'pnl':>10} {'ret%':>8} {'dd%':>7} {'min':>8} "
        f"{'winS%':>6} blew  range",
        flush=True,
    )
    for lev in (5.0, 10.0):
        block = {}
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            r = window(legs, n, eq0=EQ0, lever=lev)
            block[lab] = r
            print(
                f"{lev:>3.0f}x {lab:>4} {r['pnl']:10.1f} {r['ret_pct']:8.1f} {r['dd']:7.2f} "
                f"{r['min_eq']:8.1f} {r['win_sess_pct']:6.1f} {str(r['blew']):5s} {r['range']}",
                flush=True,
            )
        report["by_lever"][str(lev)] = block
        print(flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
