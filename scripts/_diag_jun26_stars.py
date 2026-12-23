#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose Jun26 star losses from daily CSVs."""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
files = sorted(FLOW.glob("F_flip05_sl10_stars_jun26*_jun26_daily.csv"))


def load(p: Path) -> list[dict]:
    # columns by position (Chinese headers fragile in some shells)
    # 0日期 1已实现 2市值 3当日盈亏 4收益率 5dd 6峰值 7最低 8开仓 9止盈 10trail 11止损 ...
    out = []
    with p.open(encoding="utf-8-sig", newline="") as f:
        rdr = csv.reader(f)
        header = next(rdr)
        for row in rdr:
            if len(row) < 12:
                continue
            out.append(
                {
                    "day": row[0],
                    "eq": float(row[1]),
                    "pnl": float(row[3]),
                    "ret": float(row[4]),
                    "peak": float(row[6]),
                    "ent": int(row[8]),
                    "trail": int(row[10]),
                    "sl": int(row[11]),
                    "closes": int(row[14]) if len(row) > 14 else 0,
                }
            )
    return out


print("=== killer days ===")
for tag in ("a5g05_cs2_mfb10", "a5g05_dsl2_mfb10", "a5g05_mfb10"):
    p = FLOW / f"F_flip05_sl10_stars_jun26_s8_eq500_min100_{tag}_jun26_daily.csv"
    rows = load(p)
    ranked = sorted(rows, key=lambda r: r["pnl"])
    peak = max(r["peak"] for r in rows)
    print(f"\n## {tag} end={rows[-1]['eq']:.1f} peak={peak:.0f}")
    print("worst 8:")
    for r in ranked[:8]:
        print(
            f"  {r['day']} pnl={r['pnl']:+.1f} ({r['ret']:.1f}%) "
            f"eq={r['eq']:.1f} ent={r['ent']} trail={r['trail']} sl={r['sl']}"
        )
    print(
        f"month: ent={sum(r['ent'] for r in rows)} "
        f"trail={sum(r['trail'] for r in rows)} sl={sum(r['sl'] for r in rows)}"
    )

print("\n=== shared top-3 worst dates ===")
votes: dict[str, list] = defaultdict(list)
for p in files:
    tag = p.name.split("eq500_min100_")[-1].replace("_jun26_daily.csv", "")
    rows = load(p)
    for r in sorted(rows, key=lambda x: x["pnl"])[:3]:
        votes[r["day"]].append((tag, r["pnl"]))
for d, items in sorted(votes.items(), key=lambda x: (-len(x[1]), sum(i[1] for i in x[1]))):
    avg = sum(x[1] for x in items) / len(items)
    print(f"{d} votes={len(items)} avg_pnl={avg:.0f}")

print("\n=== equity path a5g05_cs2_mfb10 ===")
for r in load(FLOW / "F_flip05_sl10_stars_jun26_s8_eq500_min100_a5g05_cs2_mfb10_jun26_daily.csv"):
    print(
        f"{r['day']} eq={r['eq']:7.1f} pnl={r['pnl']:+7.1f} "
        f"ent={r['ent']:2d} trail={r['trail']:2d} sl={r['sl']}"
    )
