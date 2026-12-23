#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from pathlib import Path
import csv

flow = Path("runs/bt_flows")


def series(path: Path):
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    keys = list(rows[0].keys())
    dayk, eqk, retk = keys[0], keys[2], keys[4]
    return {r[dayk]: (float(r[eqk]), float(r[retk])) for r in rows}


pairs = [
    ("hedge05", "F_flip05_sl10_hedge_y2526_eq500_min100_hedge05_y2526_daily.csv"),
    ("band05_10", "F_flip05_sl10_hedge_band_y2526_eq500_min100_band05_10_y2526_daily.csv"),
    ("band05_15", "F_flip05_sl10_hedge_band_y2526_eq500_min100_band05_15_y2526_daily.csv"),
    ("hedge05_f4", "F_flip05_sl10_hedge_flip4_y2526_eq500_min100_hedge05_y2526_daily.csv"),
    ("ch3", "F_flip05_sl10_hedge_ch_rec_y2526_eq500_min100_ch3_y2526_daily.csv"),
]
Ss = {}
for lab, name in pairs:
    p = flow / name
    if p.exists():
        Ss[lab] = series(p)
        last = list(Ss[lab].items())[-1]
        print(lab, "n", len(Ss[lab]), "end", last)

h, b = Ss["hedge05"], Ss["band05_10"]
common = sorted(set(h) & set(b))
print("\ncommon hedge05 vs band05_10:", len(common), common[0], "->", common[-1])
print(f"{'day':12} {'hedge05':>9} {'band05_10':>9} {'delta':>8} {'h_ret':>7} {'b_ret':>7}")
for d in common:
    print(
        f"{d}  {h[d][0]:8.1f}  {b[d][0]:8.1f}  {b[d][0]-h[d][0]:+7.1f}  "
        f"{h[d][1]:+6.1f}  {b[d][1]:+6.1f}"
    )
print(
    "overlap end: hedge",
    h[common[-1]][0],
    "band",
    b[common[-1]][0],
    "delta",
    b[common[-1]][0] - h[common[-1]][0],
)
print(
    "peak on overlap: hedge",
    max(h[d][0] for d in common),
    "band",
    max(b[d][0] for d in common),
)

if "ch3" in Ss:
    c = Ss["ch3"]
    cc = sorted(set(h) & set(b) & set(c))
    print("\ntriple last", cc[-1])
    print(
        f"eq hedge={h[cc[-1]][0]:.1f} band={b[cc[-1]][0]:.1f} ch3={c[cc[-1]][0]:.1f}"
    )
    print(
        f"peak hedge={max(h[d][0] for d in cc):.0f} "
        f"band={max(b[d][0] for d in cc):.0f} "
        f"ch3={max(c[d][0] for d in cc):.0f}"
    )

# Sep-only score: how many green days / total ret
print("\n=== Sep quality (overlap) ===")
for lab in ("hedge05", "band05_10", "band05_15", "hedge05_f4"):
    if lab not in Ss:
        continue
    days = [d for d in common if d.startswith("2025-09")] if lab != "hedge05_f4" else sorted(Ss[lab])
    if lab == "hedge05_f4":
        days = [d for d in sorted(set(Ss[lab]) & set(h)) if d.startswith("2025-09")]
    s = Ss[lab]
    rets = [s[d][1] for d in days if d in s]
    if not rets:
        continue
    print(
        f"{lab:12} n={len(rets)} sum_ret%={sum(rets):+.1f} "
        f"green={sum(1 for x in rets if x>0)}/{len(rets)} "
        f"end_eq={s[days[-1]][0]:.1f} peak={max(s[d][0] for d in days):.0f}"
    )
