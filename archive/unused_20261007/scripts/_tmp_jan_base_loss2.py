# -*- coding: utf-8 -*-
import json
from collections import defaultdict

trades = json.load(open(r"D:/okxuai/runs/bt_flows/F_trades_A_bj01_ps60_h1div_jan26.json", encoding="utf-8"))

# peak day by running eq_after max
peak_eq = 500
peak_day = "2026-01-01"
for t in trades:
    if t["eq_after"] > peak_eq:
        peak_eq = t["eq_after"]
        peak_day = t["day"]
print(f"peak after trade: day={peak_day} eq={peak_eq:.1f}")

pre = [t for t in trades if t["day"] <= "2026-01-04"]
post = [t for t in trades if t["day"] > "2026-01-04"]
print(f"through 1/4: sum={sum(t['pnl'] for t in pre):+.1f} n={len(pre)} end~{pre[-1]['eq_after']:.1f}")
print(f"after 1/4:   sum={sum(t['pnl'] for t in post):+.1f} n={len(post)} end={post[-1]['eq_after']:.1f}")

print("\n=== after 1/4 by side/reason ===")
b = defaultdict(lambda: [0, 0.0])
for t in post:
    k = f"{t['side']}/{t['reason']}"
    b[k][0] += 1
    b[k][1] += t["pnl"]
for k, (n, p) in sorted(b.items(), key=lambda x: x[1][1]):
    print(f"  {k:28} n={n:3} sum={p:+8.1f}")

print("\n=== entry hour (BJ) for losses ===")
for hour in ("00", "01"):
    xs = [t for t in trades if t["entry_bj"][11:13] == hour and t["pnl"] < 0]
    print(f"  H{hour} loss n={len(xs)} sum={sum(t['pnl'] for t in xs):+.1f}")
    # top reasons
    rb = defaultdict(float)
    for t in xs:
        rb[f"{t['side']}/{t['reason']}"] += t["pnl"]
    for k, p in sorted(rb.items(), key=lambda x: x[1])[:5]:
        print(f"    {k}: {p:+.1f}")

print("\n=== long peak_stall: hold & entry hour ===")
lps = [t for t in trades if t["side"] == "long" and t["reason"] == "peak_stall"]
print(f"  n={len(lps)} sum={sum(t['pnl'] for t in lps):+.1f}")
print(f"  hold<=1.1h: {sum(1 for t in lps if t['hold_h']<=1.1)} / {len(lps)}")
print(f"  entry H01: {sum(1 for t in lps if t['entry_bj'][11:13]=='01')}")
print(f"  entry H00: {sum(1 for t in lps if t['entry_bj'][11:13]=='00')}")

print("\n=== cliff narrative eq path ===")
# key days from daily
import csv
rows = list(csv.DictReader(open(r"D:/okxuai/runs/bt_flows/F_overnight_A_bj01_ps60_h1div_jan26_daily.csv", encoding="utf-8-sig")))
keys = list(rows[0].keys())
for r in rows:
    d = r[keys[0]]
    eq = float(r[keys[1]])
    if d in ("2026-01-01","2026-01-04","2026-01-06","2026-01-13","2026-01-15","2026-01-22","2026-01-25","2026-01-31"):
        print(f"  {d} eq={eq:.1f} pnl={float(r[keys[3]]):+.1f} ent={r[keys[8]]} trail={r[keys[10]]} sl={r[keys[11]]}")

# long entry days that dominate losses
print("\n=== long entries clustered (same day multi) ===")
by_entry_day = defaultdict(list)
for t in trades:
    if t["side"] != "long":
        continue
    ed = t["entry_bj"][:10]
    by_entry_day[ed].append(t)
for d, xs in sorted(by_entry_day.items()):
    if len(xs) < 2 and sum(t["pnl"] for t in xs) > -40:
        continue
    print(f"  enter {d} n={len(xs)} sum={sum(t['pnl'] for t in xs):+.1f} "
          + ", ".join(f"{t['inst'].split('-')[0]}/{t['reason']}/{t['pnl']:+.0f}" for t in xs))
