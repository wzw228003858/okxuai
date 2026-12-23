#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dump concrete backtest legs around min-equity sessions."""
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
OUT = ROOT / "runs" / "retest_min_eq_trades.json"

# key troughs from previous analysis
TARGETS = {
    "5x": {
        "1m": [("2026-07-02", 1), ("2026-07-06", 0)],
        "3m": [("2026-03-26", 0)],
        "6m": [("2025-12-30", 1), ("2026-01-04", 1), ("2026-01-06", 0), ("2026-01-06", 1)],
        "1y": [
            ("2025-10-07", 1),
            ("2025-10-21", 0),
            ("2025-10-21", 1),
            ("2025-10-24", 0),
            ("2025-10-27", 0),
        ],
    },
    "10x": {
        "6m": [("2026-03-01", 0), ("2026-03-01", 1)],
        "1y": [("2025-07-26", 1), ("2025-09-10", 1), ("2025-09-12", 0)],
    },
}


def window_legs(legs, n_days: int):
    days_sorted = sorted({x["day"] for x in legs})
    keep = set(days_sorted[-n_days:] if len(days_sorted) > n_days else days_sorted)
    return [x for x in legs if x["day"] in keep]


def simulate_with_details(legs, *, eq0: float, lever: float, want: set[tuple[str, int]]):
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    out = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq <= 0:
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        sess_pnl = 0.0
        legs_out = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret_c = max(-0.25, min(0.25, ret))
            notional = margin * lever
            fee = notional * FEE * 2
            pnl = notional * ret_c - fee
            sess_pnl += pnl
            legs_out.append(
                {
                    "inst": x.get("inst") or x.get("instId") or x.get("symbol") or x.get("code"),
                    "side": "short",
                    "o": round(float(x["o"]), 6),
                    "h": round(float(x["h"]), 6),
                    "l": round(float(x["l"]), 6),
                    "c": round(float(x["c"]), 6),
                    "ret_pct": round(ret_c * 100, 3),
                    "exit": reason,
                    "margin": round(margin, 2),
                    "notional": round(notional, 2),
                    "pnl": round(pnl, 2),
                    "fee": round(fee, 2),
                    "disp": x.get("disp"),
                    "vol": x.get("vol") or x.get("day_vol"),
                    "prev_ret": x.get("ret") or x.get("abs_ret") or x.get("prev_ret"),
                }
            )
        eq_before = eq
        eq += sess_pnl
        key = (day, hour)
        if key in want:
            out.append(
                {
                    "day": day,
                    "hour": hour,
                    "lever": lever,
                    "eq_before": round(eq_before, 2),
                    "eq_after": round(eq, 2),
                    "session_pnl": round(sess_pnl, 2),
                    "budget": round(budget, 2),
                    "n_legs": len(legs_out),
                    "legs": legs_out,
                }
            )
        if eq <= 0:
            break
    return out


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    # inspect leg keys once
    if legs:
        print("leg keys:", sorted(legs[0].keys()), flush=True)
        print("sample:", {k: legs[0].get(k) for k in list(legs[0])[:20]}, flush=True)

    report = {"name": "min_eq_session_trades", "eq0": EQ0, "sl": SL, "sessions": {}}

    for lev_label, windows in TARGETS.items():
        lev = float(lev_label.replace("x", ""))
        for lab, days in windows.items():
            n = {"1m": 30, "3m": 90, "6m": 180, "1y": 365}[lab]
            wlegs = window_legs(legs, n)
            want = set(days)
            details = simulate_with_details(wlegs, eq0=EQ0, lever=lev, want=want)
            key = f"{lev_label}_{lab}"
            report["sessions"][key] = details
            print(f"\n===== {key} =====", flush=True)
            for s in details:
                print(
                    f"{s['day']} H{s['hour']:02d}  "
                    f"eq {s['eq_before']} -> {s['eq_after']}  "
                    f"pnl={s['session_pnl']}  legs={s['n_legs']}",
                    flush=True,
                )
                for L in s["legs"]:
                    print(
                        f"  {L['inst']} short  "
                        f"o={L['o']} h={L['h']} l={L['l']} c={L['c']}  "
                        f"ret={L['ret_pct']}% exit={L['exit']}  "
                        f"mgn={L['margin']} notional={L['notional']} pnl={L['pnl']}",
                        flush=True,
                    )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
