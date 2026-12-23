#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Explain which years / why blow for rank-timing compare."""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

BJ = timezone(timedelta(hours=8))
spec = importlib.util.spec_from_file_location(
    "cmp", ROOT / "scripts" / "_bt_rank_prev_vs_same_hour.py"
)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


def panel_span(panel: dict) -> tuple[str, str, int]:
    ts0 = ts1 = None
    for rows in panel.values():
        if not rows:
            continue
        a, b = int(rows[0][0]), int(rows[-1][0])
        ts0 = a if ts0 is None else min(ts0, a)
        ts1 = b if ts1 is None else max(ts1, b)
    assert ts0 is not None and ts1 is not None
    return (
        datetime.fromtimestamp(ts0 / 1000, BJ).strftime("%Y-%m-%d"),
        datetime.fromtimestamp(ts1 / 1000, BJ).strftime("%Y-%m-%d"),
        len(panel),
    )


def walk_detail(days: list[dict]) -> None:
    eq = d.EQ0
    path = []
    blew_at = None
    for row in days:
        eq += row["day_pnl"]
        path.append(
            {
                "day": row["day"],
                "pnl": round(row["day_pnl"], 1),
                "n_sl": row["n_sl"],
                "n_legs": row["n_legs"],
                "eq": round(eq, 1),
            }
        )
        if eq <= 0 and blew_at is None:
            blew_at = row["day"]
            break
    worst = sorted(path, key=lambda x: x["pnl"])[:10]
    print(f"  window {days[0]['day']} -> {days[-1]['day']}  n={len(days)}")
    r = d.run_path(days)
    print(
        f"  end_eq={r['equity1']} pnl={r['pnl']} dd={r['dd']}% "
        f"blew={r['blew']} blew_day={r.get('blew_day')}"
    )
    print("  worst days:")
    for x in worst:
        print(
            f"    {x['day']}  day_pnl={x['pnl']:8.1f}  "
            f"SL腿={x['n_sl']}/{x['n_legs']}  eq_after={x['eq']:8.1f}"
        )
    if blew_at:
        # show last 5 days before blow inclusive
        idx = next(i for i, x in enumerate(path) if x["day"] == blew_at)
        lo = max(0, idx - 4)
        print(f"  path into blow ({path[lo]['day']}..{blew_at}):")
        for x in path[lo : idx + 1]:
            print(
                f"    {x['day']}  pnl={x['pnl']:8.1f}  "
                f"SL={x['n_sl']}/{x['n_legs']}  eq={x['eq']:8.1f}"
            )


def analyze(name: str, build_fn, panel: dict) -> None:
    legs = []
    for h in (0, 1):
        snaps = build_fn(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=mod.TOP_N))
    days = d.day_pnls(legs, mod.GATES, mod.TOP_N, mod.LEVER, sl=mod.SL, mode="calendar")
    print(f"\n======== {name} ========", flush=True)
    print(f"full calendar days={len(days)}  {days[0]['day']} -> {days[-1]['day']}")
    print("--- 1m (last 30 calendar trade-days) ---")
    walk_detail(days[-30:] if len(days) > 30 else days)
    print("--- 1y (last 365 calendar trade-days) ---")
    walk_detail(days[-365:] if len(days) > 365 else days)


def main() -> int:
    panel = d.load_panel()
    a, b, n = panel_span(panel)
    print(f"1H panel: {n} insts, candle span {a} -> {b}")
    print("Windows are trailing N *calendar days with trades* ending at panel tip.")
    print("Seed EQ0=500, F gates, Top3, SL10%, 5x, H00+H01; fixed margin per session.")
    analyze("A same_hour_close (old BT)", bj.build_snaps, panel)
    analyze("B prev_hour_close", mod.build_snaps_rank_prev_hour, panel)
    analyze("C open24", mod.build_snaps_rank_open24, panel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
