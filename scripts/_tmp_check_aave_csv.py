# -*- coding: utf-8 -*-
import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
MONTHS = (
    "jan25 feb25 mar25 apr25 may25 jun25 jul25 aug25 sep25 "
    "oct25 nov25 dec25 jan26 feb26 mar26 apr26 may26 jun26 jul26 aug26 sep26"
).split()
ENDS = {
    "jan25": "2025-01-31",
    "feb25": "2025-02-28",
    "mar25": "2025-03-31",
    "apr25": "2025-04-30",
    "may25": "2025-05-31",
    "jun25": "2025-06-30",
    "jul25": "2025-07-31",
    "aug25": "2025-08-31",
    "sep25": "2025-09-30",
    "oct25": "2025-10-31",
    "nov25": "2025-11-30",
    "dec25": "2025-12-31",
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "mar26": "2026-03-31",
    "apr26": "2026-04-30",
    "may26": "2026-05-31",
    "jun26": "2026-06-30",
    "jul26": "2026-07-31",
    "aug26": "2026-08-31",
    "sep26": "2026-09-30",
}
TAG = "A_bj01_sm_slv06_aave"
ok_n = 0
for lab in MONTHS:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    if not p.exists():
        print(f"{lab} MISSING")
        continue
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    end = last.get("日期") if last else None
    eq = last.get("已实现权益") if last else None
    good = end == ENDS[lab]
    ok_n += int(good)
    print(f"{lab} end={end} eq={eq} ok={good}")
print(f"complete={ok_n}/{len(MONTHS)}")
