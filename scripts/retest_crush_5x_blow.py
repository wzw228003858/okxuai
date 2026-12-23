#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""5x leverage stress: track min equity / blow-up. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_pnl_boost_keys as boost  # noqa: E402
import retest_pnl_boost_clean as rt  # noqa: E402

OUT = ROOT / "runs" / "retest_crush_5x_blow.json"
EQ0 = 500.0
LEV = 5.0
MIN_DAY = 5_000_000.0


def run_path(days: list[dict]) -> dict:
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    min_eq = eq
    blew = False
    blew_i = None
    floored = False
    for i, d in enumerate(days):
        if floored:
            break
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if eq <= 0:
            blew = True
            blew_i = i
            min_eq = min(min_eq, eq)
            eq = 0.0
            floored = True
            break
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        min_eq = min(min_eq, eq)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "equity1": round(eq, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_at_idx": blew_i,
        "near_lt100": min_eq < 100,
        "near_lt50": min_eq < 50,
    }


def window(days, n):
    return days[-n:] if len(days) > n else days


def main() -> int:
    panel = diag.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=MIN_DAY)
        legs.extend(boost.widen_legs(snaps, h))

    cands = [
        ("baseline_t5", rt.BASELINE["gates"], 5, "calendar"),
        (
            "D_top3_abs30_allowUp",
            {**rt.BASELINE["gates"], "max_abs_ret": 0.30, "skip_btc_up": False},
            3,
            "calendar",
        ),
        (
            "H_top3_disp5_abs30_allowUp",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 20e6,
                "min_abs_ret": 0.03,
                "max_abs_ret": 0.30,
                "skip_btc_up": False,
            },
            3,
            "calendar",
        ),
        (
            "F_both_hours_calendar",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [0, 1],
                "min_disp": 0.08,
                "min_vol": 20e6,
                "min_abs_ret": 0.03,
                "max_abs_ret": 0.30,
                "skip_btc_up": False,
            },
            3,
            "calendar",
        ),
        (
            "E_top1_abs30_allowUp",
            {**rt.BASELINE["gates"], "max_abs_ret": 0.30, "skip_btc_up": False},
            1,
            "calendar",
        ),
        (
            "L_session_both_hours",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [0, 1],
                "min_disp": 0.08,
                "min_vol": 20e6,
                "min_abs_ret": 0.03,
                "max_abs_ret": 0.30,
                "skip_btc_up": False,
            },
            3,
            "session",
        ),
    ]

    print(f"lever={LEV}x equity0={EQ0}  blow=equity<=0  near=<100U", flush=True)
    hdr = f"{'name':32s} {'30pnl':>8} {'30dd':>6} {'min30':>7} {'180pnl':>8} {'180dd':>6} {'min180':>7} {'full_min':>8} blew"
    print(hdr, flush=True)

    out = {"live": False, "lever": LEV, "equity0": EQ0, "results": []}
    for name, gates, top, mode in cands:
        days = rt.build_calendar_days(legs, gates, top, lever=LEV, mode=mode)
        w30 = run_path(window(days, 30))
        w60 = run_path(window(days, 60))
        w90 = run_path(window(days, 90))
        w180 = run_path(window(days, 180))
        full = run_path(days)
        segs = []
        for s in range(3):
            lo, hi = s * 30, (s + 1) * 30
            if hi > len(days):
                break
            chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
            segs.append(run_path(chunk)["pnl"])
        goods = sum(1 for x in segs if x > 0)
        row = {
            "name": name,
            "gates": gates,
            "top_n": top,
            "mode": mode,
            "30d": w30,
            "60d": w60,
            "90d": w90,
            "180d": w180,
            "full": full,
            "seg_pnls": [round(x, 1) for x in segs],
            "green_segs": f"{goods}/{len(segs)}",
        }
        out["results"].append(row)
        print(
            f"{name:32s} {w30['pnl']:8.1f} {w30['dd']:6.2f} {w30['min_eq']:7.1f} "
            f"{w180['pnl']:8.1f} {w180['dd']:6.2f} {w180['min_eq']:7.1f} "
            f"{full['min_eq']:8.1f} {str(full['blew'])}",
            flush=True,
        )

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
