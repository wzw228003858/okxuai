#!/usr/bin/env python3
import csv
from pathlib import Path

p = Path(r"D:\okxuai\runs\bt_flows\live_v0560_fsl10_2021now_intrabar_eq500_daily.csv")
rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
print(f"days={len(rows)} {rows[0]['日期']}→{rows[-1]['日期']}")
print("--- active days ---")
peak = 500.0
for r in rows:
    mtm = float(r["市值权益"])
    ent = int(r["当日开仓"])
    tp = int(r["当日止盈"])
    sl = int(r["当日止损"])
    dp = float(r["当日盈亏"])
    peak = max(peak, float(r["权益峰值"] or mtm))
    if ent or tp or sl or abs(dp) > 0.5:
        print(
            f"{r['日期']} mtm={mtm:7.1f} pnl={dp:+7.1f} "
            f"ent={ent:2d} tp={tp:2d} sl={sl:2d} open={r['日终持仓']} "
            f"dd={float(r['累计最大回撤%']):5.1f}%"
        )
print("--- end ---")
print(rows[-1]["日期"], "mtm", rows[-1]["市值权益"], "realized", rows[-1]["已实现权益"])
# big loss days
print("--- top loss days ---")
loss = sorted(rows, key=lambda x: float(x["当日盈亏"]))[:8]
for r in loss:
    print(f"{r['日期']} pnl={float(r['当日盈亏']):+.1f} mtm={r['市值权益']} ent={r['当日开仓']} sl={r['当日止损']}")
