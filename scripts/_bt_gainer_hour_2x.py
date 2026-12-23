#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-sweep 涨幅榜 at 2x (same gates) — look for any stable hours."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_gainer_hour_sweep as g  # noqa: E402
import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

# monkeypatch lever in simulate via wrapping
ORIG = g.LEVER


def main() -> int:
    g.LEVER = 2.0
    print("loading…", flush=True)
    panel = d.load_panel()
    snap_cache = {h: bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY) for h in range(24)}
    hour_sets = [(h,) for h in range(24)] + [(0, 1), (8, 9), (12, 13), (16, 17), (19,), (20, 21)]
    ranked = []
    for sname, side in (("fade_short_gain", "sell"), ("mom_long_gain", "buy")):
        print(f"\n=== {sname} @2x ===", flush=True)
        print(f"{'hours':10s} {'1m':>10} {'3m':>10} {'6m':>10} {'12m':>10} {'12dd':>6} g", flush=True)
        for hours in hour_sets:
            legs = []
            for h in hours:
                legs.extend(g.legs_gainers(snap_cache[h], h, side=side))
            if not legs:
                continue
            days = {x["day"] for x in legs}
            wins = g.windows(days)
            block = {w: g.simulate([x for x in legs if x["day"] in kd], n_win=len(hours)) for w, kd in wins.items()}
            green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > g.EQ0 and not block[w]["blew"])
            key = f"{sname}|H{'+'.join(f'{h:02d}' for h in hours)}"
            ranked.append((green, block["12m"]["end"], -block["12m"]["dd"], key, block))
            label = "+".join(f"{h:02d}" for h in hours)
            print(
                f"H{label:8s} {block['1m']['end']:10.1f} {block['3m']['end']:10.1f} "
                f"{block['6m']['end']:10.1f} {block['12m']['end']:10.1f} {block['12m']['dd']:6.1f} {green}",
                flush=True,
            )
    ranked.sort(reverse=True)
    print("\n=== Top by green then 12m ===", flush=True)
    for green, end, ndd, key, block in ranked[:15]:
        print(
            f"{key:40s} g={green}/4 12m={end:.1f} dd={-ndd:.1f} "
            f"1m={block['1m']['end']:.1f} 3m={block['3m']['end']:.1f} 6m={block['6m']['end']:.1f}",
            flush=True,
        )
    stable = [x for x in ranked if x[0] >= 4 and x[1] > g.EQ0]
    print(f"\nstable 4/4 count={len(stable)}", flush=True)
    g.LEVER = ORIG
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
