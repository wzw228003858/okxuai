#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare our BTC bull definition vs common MA200 / stack variants."""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402


def main() -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    closes = a6.build_bj_daily_closes(maps.get("BTC-USDT-SWAP") or {})
    days = [d for d, _ in closes if d >= "2021-01-01"]

    def our(day: str) -> str:
        return a6.trend_regime_at(closes, day, ma_fast=50, ma_slow=200)

    def xs_before(day: str) -> list[float]:
        return [c for d, c in closes if d < day]

    def above200(day: str) -> bool | None:
        xs = xs_before(day)
        if len(xs) < 200:
            return None
        return xs[-1] > sum(xs[-200:]) / 200.0

    def ma50_gt_200(day: str) -> bool | None:
        xs = xs_before(day)
        if len(xs) < 200:
            return None
        return (sum(xs[-50:]) / 50.0) > (sum(xs[-200:]) / 200.0)

    by_y: dict[str, Counter] = defaultdict(Counter)
    for d in days:
        by_y[d[:4]][our(d)] += 1

    print("Our regime (close>MA50>MA200 / close<MA50<MA200):")
    for y in sorted(by_y):
        c = by_y[y]
        n = sum(c.values()) or 1
        print(
            f"  {y}: bull={c['bull']} ({100*c['bull']/n:.0f}%)  "
            f"range={c['range']} ({100*c['range']/n:.0f}%)  "
            f"bear={c['bear']} ({100*c['bear']/n:.0f}%)"
        )

    print("\n2023 by month:")
    m: dict[str, Counter] = defaultdict(Counter)
    for d in days:
        if d.startswith("2023"):
            m[d[:7]][our(d)] += 1
    for k in sorted(m):
        c = m[k]
        print(f"  {k}: bull={c['bull']:2d} range={c['range']:2d} bear={c['bear']:2d}")

    print("\nVs 'price > MA200' only:")
    for y in ["2021", "2022", "2023", "2024", "2025", "2026"]:
        bull_a = bull_b = above_not_ours = ours_not_above = 0
        n = 0
        for d in days:
            if not d.startswith(y):
                continue
            a = above200(d)
            if a is None:
                continue
            n += 1
            r = our(d)
            if r == "bull" and a:
                bull_a += 1
            if r == "bull" and not a:
                ours_not_above += 1
            if a and r != "bull":
                above_not_ours += 1
            if a:
                bull_b += 1
        if n == 0:
            continue
        print(
            f"  {y}: days_above200={bull_b}  our_bull={by_y[y]['bull']}  "
            f"above200_but_not_our_bull={above_not_ours}  "
            f"our_bull_but_below200={ours_not_above}"
        )

    print("\nVs 'MA50 > MA200' only (ignore price):")
    for y in ["2023", "2024", "2025"]:
        stack = ours = both = 0
        for d in days:
            if not d.startswith(y):
                continue
            s = ma50_gt_200(d)
            if s is None:
                continue
            r = our(d)
            if s:
                stack += 1
            if r == "bull":
                ours += 1
            if s and r == "bull":
                both += 1
        print(f"  {y}: MA50>MA200 days={stack}  our_bull={ours}  intersection={both}")

    last = [d for d in days if d >= "2025-08-28"]
    c = Counter(our(d) for d in last)
    n = len(last) or 1
    print(
        f"\nlast1y: bull={c['bull']} ({100*c['bull']/n:.0f}%)  "
        f"range={c['range']} ({100*c['range']/n:.0f}%)  "
        f"bear={c['bear']} ({100*c['bear']/n:.0f}%)"
    )
    a200 = sum(1 for d in last if above200(d))
    print(f"last1y price>MA200 days={a200} ({100*a200/n:.0f}%)")


if __name__ == "__main__":
    main()
