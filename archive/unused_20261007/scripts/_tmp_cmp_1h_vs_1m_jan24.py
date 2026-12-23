#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv
from pathlib import Path

base = Path("runs/bt_flows")
h = list(
    csv.DictReader(
        (
            base
            / "F_flip05_sl10_pure_majors_jan24_s8_eq500_min100_A_oldpath_jan24_daily.csv"
        ).open(encoding="utf-8-sig")
    )
)
m = list(
    csv.DictReader(
        (
            base
            / "F_flip05_sl10_pure_majors_jan24_s8_eq500_min100_A_oldpath_1m_jan24_daily.csv"
        ).open(encoding="utf-8-sig")
    )
)
hm = {r["日期"]: r for r in h}
mm = {r["日期"]: r for r in m}
print("A jan24  majors/divx 1H vs 1m")
print(f"{'day':10} {'1H_eq':>8} {'1m_eq':>8} {'d':>8} {'1H_pnl':>8} {'1m_pnl':>8}")
gaps = []
for d in sorted(hm):
    a, b = hm[d], mm[d]
    ae, be = float(a["已实现权益"]), float(b["已实现权益"])
    ap, bp = float(a["当日盈亏"]), float(b["当日盈亏"])
    gaps.append((abs(ap - bp), d, ap, bp, ae, be))
    if abs(ap - bp) > 20 or d.endswith(("03", "08", "13", "23")):
        print(f"{d} {ae:8.1f} {be:8.1f} {be-ae:+8.1f} {ap:+8.1f} {bp:+8.1f}")
print("\ntop |pnl| gaps:")
for _, d, ap, bp, ae, be in sorted(gaps, reverse=True)[:6]:
    print(f"  {d} 1H_pnl={ap:+.1f} 1m_pnl={bp:+.1f} d={bp-ap:+.1f}")
print(
    f"\nmonth 1H={float(h[-1]['已实现权益']):.1f} 1m={float(m[-1]['已实现权益']):.1f}"
)
print(
    "ent",
    sum(int(float(x["当日开仓"])) for x in h),
    "->",
    sum(int(float(x["当日开仓"])) for x in m),
)
