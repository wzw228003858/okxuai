#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
day = "2025-09-18"
print("=== reclaim TAG Sep18 ===")
for f in sorted(FLOW.glob("F_sl10_fix_reclaim_day_open_precise1m_eq500_last1y_*_daily.csv")):
    lab = f.name.split("last1y_")[-1].replace("_daily.csv", "")
    rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
    hit = [r for r in rows if r.get("日期") == day]
    if not hit:
        print(f"{lab:28} no Sep18 yet last={rows[-1]['日期'] if rows else '?'}")
        continue
    r = hit[0]
    print(
        f"{lab:28} pnl={float(r['当日盈亏']):+.1f} ret={float(r['当日收益率%']):+.1f}% "
        f"ent={r['当日开仓']} tp={r['当日止盈']} sl={r['当日止损']} eod={r['日终持仓']} "
        f"mtm={float(r['市值权益']):.1f}"
    )
