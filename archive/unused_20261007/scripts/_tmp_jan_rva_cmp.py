# -*- coding: utf-8 -*-
import csv
from pathlib import Path

flow = Path(r"D:/okxuai/runs/bt_flows")
knives = ["base", "sk0", "sk2", "p1only", "a10"]
days = [
    "2026-01-01",
    "2026-01-04",
    "2026-01-15",
    "2026-01-22",
    "2026-01-25",
    "2026-01-28",
    "2026-01-31",
]

print("day          " + " ".join(f"{k:>8}" for k in knives))
for d in days:
    row = [f"{d:12}"]
    for k in knives:
        p = flow / f"F_overnight_A_bj01_rva_{k}_jan26_daily.csv"
        eq = "--"
        for r in csv.DictReader(p.open(encoding="utf-8-sig")):
            if list(r.values())[0] == d:
                eq = f"{float(list(r.values())[1]):.0f}"
                break
        row.append(f"{eq:>8}")
    print(" ".join(row))

print()
print(f"{'knife':8} {'ent':>4} {'trail':>5} {'sl':>4} {'end':>7} {'peak':>7} {'dd':>5}")
for k in knives:
    p = flow / f"F_overnight_A_bj01_rva_{k}_jan26_daily.csv"
    rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
    keys = list(rows[0].keys())
    ent = sum(int(float(r[keys[8]] or 0)) for r in rows)
    trail = sum(int(float(r[keys[10]] or 0)) for r in rows)
    sl = sum(int(float(r[keys[11]] or 0)) for r in rows)
    end = float(rows[-1][keys[1]])
    peak = max(float(r[keys[6]]) for r in rows)
    dd = float(rows[-1][keys[5]])
    print(f"{k:8} {ent:4} {trail:5} {sl:4} {end:7.1f} {peak:7.1f} {dd:5.1f}")

# day1 detail
print("\n=== 1/1 detail (eq, pnl, ent, trail, sl) ===")
for k in knives:
    p = flow / f"F_overnight_A_bj01_rva_{k}_jan26_daily.csv"
    r = next(csv.DictReader(p.open(encoding="utf-8-sig")))
    vals = list(r.values())
    print(
        f"{k:8} eq={float(vals[1]):.1f} pnl={float(vals[3]):+.1f} "
        f"ent={vals[8]} trail={vals[10]} sl={vals[11]}"
    )
