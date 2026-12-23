#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scan hour_side daily CSVs: equity < 100 => dead."""
from __future__ import annotations

import csv
import re
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
pat = re.compile(r"F_flip05_hour_side_4y_eq500_(.+)_(y\d+)_daily\.csv$")

for f in sorted(FLOW.glob("F_flip05_hour_side_4y_eq500*_daily.csv")):
    m = pat.match(f.name)
    if not m:
        print("skip", f.name)
        continue
    v, w = m.group(1), m.group(2)
    eq_min = None
    last = None
    below_day = None
    n = 0
    with f.open(encoding="utf-8", newline="") as fh:
        r = csv.DictReader(fh)
        cols = r.fieldnames or []
        eq_keys = [k for k in cols if k and k.lower() in {"equity", "eq", "mtm", "equity_end", "eq_eod", "eq_mtm"}]
        day_keys = [k for k in cols if k and k.lower() in {"day", "date", "bj_day"}]
        for row in r:
            n += 1
            eq = None
            for k in eq_keys:
                try:
                    eq = float(row[k])
                    break
                except Exception:
                    pass
            if eq is None:
                for k, val in row.items():
                    if k in day_keys:
                        continue
                    try:
                        eq = float(val)
                        break
                    except Exception:
                        pass
            if eq is None:
                continue
            last = eq
            if eq_min is None or eq < eq_min:
                eq_min = eq
            if eq < 100 and below_day is None:
                below_day = row.get(day_keys[0]) if day_keys else "?"
    status = "DEAD" if (eq_min is not None and eq_min < 100) else "alive"
    print(
        f"{v}/{w}: {status} n={n} last={last} min={eq_min} below100@{below_day} cols={cols}"
    )
