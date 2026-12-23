# -*- coding: utf-8 -*-
"""Diagnose D baseline (double-skip) jan26 loss path."""
import json
from collections import defaultdict
from pathlib import Path

trades = json.load(
    open(r"D:/okxuai/runs/bt_flows/F_trades_A_bj01_ps60_h1div_jan26.json", encoding="utf-8")
)

print(f"n_trades={len(trades)} sum_pnl={sum(t['pnl'] for t in trades):+.1f}")
print(f"start_eq~500 end_eq_after_last={trades[-1]['eq_after']:.1f}")

# side x reason
print("\n=== side x reason ===")
bucket = defaultdict(lambda: [0, 0.0])
for t in trades:
    k = f"{t['side']}/{t['reason']}"
    bucket[k][0] += 1
    bucket[k][1] += t["pnl"]
for k, (n, p) in sorted(bucket.items(), key=lambda x: x[1][1]):
    print(f"  {k:28} n={n:3} sum={p:+8.1f}")

# worst days
print("\n=== worst exit days ===")
by = defaultdict(lambda: [0, 0.0, []])
for t in trades:
    by[t["day"]][0] += 1
    by[t["day"]][1] += t["pnl"]
    by[t["day"]][2].append(t)
for d, (n, p, xs) in sorted(by.items(), key=lambda x: x[1][1])[:8]:
    print(f"\n  {d} day_pnl={p:+.1f} n={n}")
    for t in sorted(xs, key=lambda x: x["pnl"]):
        print(
            f"    {t['inst']:22} {t['side']:5} {t['reason']:16} "
            f"pnl={t['pnl']:+7.1f} rr={t.get('rank_ret') or 0:+.3f} "
            f"hold={t['hold_h']:.1f}h entry={t['entry_bj'][5:16]}"
        )

# killers: largest loss trades
print("\n=== top 15 loss trades ===")
for t in sorted(trades, key=lambda x: x["pnl"])[:15]:
    print(
        f"  {t['day']} {t['inst']:22} {t['side']:5} {t['reason']:16} "
        f"pnl={t['pnl']:+7.1f} rr={t.get('rank_ret') or 0:+.3f} "
        f"hold={t['hold_h']:.1f}h"
    )

# equity path from daily
import csv

rows = list(
    csv.DictReader(
        open(
            r"D:/okxuai/runs/bt_flows/F_overnight_A_bj01_ps60_h1div_jan26_daily.csv",
            encoding="utf-8-sig",
        )
    )
)
keys = list(rows[0].keys())
print("\n=== equity cliff days (realized eq drop >40) ===")
prev = 500.0
for r in rows:
    eqs = float(r[keys[1]])
    d = r[keys[0]]
    pnl = float(r[keys[3]])
    ent = int(float(r[keys[8]] or 0))
    trail = int(float(r[keys[10]] or 0))
    sl = int(float(r[keys[11]] or 0))
    if pnl < -40 or eqs < prev - 40:
        print(
            f"  {d} eq {prev:.0f}->{eqs:.0f} pnl={pnl:+.1f} "
            f"ent={ent} trail={trail} sl={sl}"
        )
    prev = eqs

# long vs short overall
print("\n=== long vs short ===")
for side in ("long", "short"):
    xs = [t for t in trades if t["side"] == side]
    print(
        f"  {side}: n={len(xs)} sum={sum(t['pnl'] for t in xs):+.1f} "
        f"wr={sum(1 for t in xs if t['pnl']>0)/max(1,len(xs)):.0%} "
        f"avg={sum(t['pnl'] for t in xs)/max(1,len(xs)):+.1f}"
    )

# trail wins vs everything else
print("\n=== winners only (pnl>0) vs losers ===")
w = [t for t in trades if t["pnl"] > 0]
l = [t for t in trades if t["pnl"] <= 0]
print(f"  win  n={len(w)} sum={sum(t['pnl'] for t in w):+.1f} avg={sum(t['pnl'] for t in w)/len(w):+.1f}")
print(f"  loss n={len(l)} sum={sum(t['pnl'] for t in l):+.1f} avg={sum(t['pnl'] for t in l)/len(l):+.1f}")

# after peak (peak eq day from daily)
peak_eq = 0
peak_day = None
for r in rows:
    pk = float(r[keys[6]])
    if pk >= peak_eq:
        peak_eq = pk
        peak_day = r[keys[0]]
print(f"\n=== after peak {peak_day} peak_eq={peak_eq:.1f} ===")
post = [t for t in trades if t["day"] > peak_day]
pre = [t for t in trades if t["day"] <= peak_day]
print(f"  pre  sum={sum(t['pnl'] for t in pre):+.1f} n={len(pre)}")
print(f"  post sum={sum(t['pnl'] for t in post):+.1f} n={len(post)}")
post_b = defaultdict(lambda: [0, 0.0])
for t in post:
    post_b[f"{t['side']}/{t['reason']}"][0] += 1
    post_b[f"{t['side']}/{t['reason']}"][1] += t["pnl"]
for k, (n, p) in sorted(post_b.items(), key=lambda x: x[1][1]):
    print(f"    {k:28} n={n:3} sum={p:+8.1f}")

# 1/15 cluster context: were they ugl/bj01 long?
print("\n=== 1/11 + 1/15 + 1/19 + 1/22 long losers detail ===")
for d in ["2026-01-11", "2026-01-15", "2026-01-19", "2026-01-22", "2026-01-24", "2026-01-25"]:
    xs = [t for t in by[d][2] if t["pnl"] < 0]
    if not xs:
        continue
    print(f"  {d}:")
    for t in xs:
        print(
            f"    {t['inst']} {t['side']} {t['reason']} pnl={t['pnl']:+.1f} "
            f"regime={t.get('regime')} hedge={t.get('hedge_side')} "
            f"entry={t['entry_bj']} hold={t['hold_h']:.1f}h"
        )
