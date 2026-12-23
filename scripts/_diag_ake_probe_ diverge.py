# -*- coding: utf-8 -*-
"""Find the first day AKE-probe equity leaves the sleeve baseline."""
import csv
from pathlib import Path

FLOW = Path(r"D:\okxuai\runs\bt_flows")
months = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26",
    "may26", "jun26", "jul26", "aug26",
]
for lab in months:
    a = FLOW / f"F_overnight_A_bj01_sm_slv06_{lab}_daily.csv"
    b = FLOW / f"F_overnight_A_bj01_sm_slv06_ake_{lab}_daily.csv"
    if not a.exists() or not b.exists():
        print(lab, "missing")
        continue
    def rows(p):
        with p.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    ra, rb = rows(a), rows(b)
    first = None
    for x, y in zip(ra, rb):
        if abs(float(x["已实现权益"]) - float(y["已实现权益"])) > 0.05:
            first = (x["日期"], float(x["已实现权益"]), float(y["已实现权益"]))
            break
    end_a = float(ra[-1]["已实现权益"]) if ra else None
    end_b = float(rb[-1]["已实现权益"]) if rb else None
    print(lab, "end", round(end_b, 1) if end_b else None, "vs", round(end_a, 1) if end_a else None, "first", first)
