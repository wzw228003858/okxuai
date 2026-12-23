#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv
from pathlib import Path

base = Path("runs/bt_flows")
old = list(
    csv.DictReader(
        (base / "F_flip05_sl10_ac24fill_s8_eq500_min200_a5g05_cs2_mfb10_jan24_daily.csv").open(
            encoding="utf-8-sig"
        )
    )
)
new = list(
    csv.DictReader(
        (
            base
            / "F_flip05_sl10_pure_majors_jan24_s8_eq500_min100_A_oldpath_jan24_daily.csv"
        ).open(encoding="utf-8-sig")
    )
)
om = {r["日期"]: r for r in old}
nm = {r["日期"]: r for r in new}
print("A jan24  old(ac24fill) vs baseline-1H")
print("month-end  old=1690.8  1H=753.9")
print()
hdr = (
    f"{'day':10} {'old_eq':>8} {'1H_eq':>8} {'d_eq':>8} "
    f"{'old_pnl':>8} {'1H_pnl':>8} {'o_ent':>5} {'1H_ent':>5} "
    f"{'o_tr':>4} {'1H_tr':>4} {'o_sl':>4} {'1H_sl':>4}"
)
print(hdr)
for d in sorted(om):
    o, n = om[d], nm[d]
    oe, ne = float(o["已实现权益"]), float(n["已实现权益"])
    op, np_ = float(o["当日盈亏"]), float(n["当日盈亏"])
    print(
        f"{d} {oe:8.1f} {ne:8.1f} {ne-oe:+8.1f} "
        f"{op:+8.1f} {np_:+8.1f} "
        f"{o['当日开仓']:>5} {n['当日开仓']:>5} "
        f"{o['当日移动止损']:>4} {n['当日移动止损']:>4} "
        f"{o['当日止损']:>4} {n['当日止损']:>4}"
    )
print()
print(
    "sum ent",
    sum(int(float(om[d]["当日开仓"])) for d in om),
    "->",
    sum(int(float(nm[d]["当日开仓"])) for d in nm),
)
print(
    "sum trail",
    sum(int(float(om[d]["当日移动止损"])) for d in om),
    "->",
    sum(int(float(nm[d]["当日移动止损"])) for d in nm),
)
print(
    "sum sl",
    sum(int(float(om[d]["当日止损"])) for d in om),
    "->",
    sum(int(float(nm[d]["当日止损"])) for d in nm),
)

# top gap days by |pnl diff|
gaps = []
for d in om:
    op = float(om[d]["当日盈亏"])
    np_ = float(nm[d]["当日盈亏"])
    gaps.append((abs(op - np_), d, op, np_))
gaps.sort(reverse=True)
print("\ntop pnl-gap days:")
for _, d, op, np_ in gaps[:6]:
    print(f"  {d}  old_pnl={op:+.1f}  1H_pnl={np_:+.1f}  d={np_-op:+.1f}")
