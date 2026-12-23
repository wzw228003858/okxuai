# -*- coding: utf-8 -*-
import json
from collections import defaultdict
from pathlib import Path

trades = json.load(open(r"D:/okxuai/runs/bt_flows/F_trades_A_bj01_ps60_h1div_jan26.json", encoding="utf-8"))

print("=== ALL entry 1/1 (base double-skip) ===")
e01 = [t for t in trades if str(t.get("entry_bj", "")).startswith("2026-01-01")]
for t in sorted(e01, key=lambda x: x["entry_ts"]):
    print(
        f"  {t['entry_bj'][11:16]} {t['inst']:22} {t['side']:5} "
        f"rr={t.get('rank_ret'):+.4f} -> {t['reason']:12} pnl={t['pnl']:+.1f} "
        f"exit={t['exit_bj'][5:16]}"
    )

print("\n=== PnL by exit day (base) ===")
by = defaultdict(float)
cnt = defaultdict(int)
sl = defaultdict(float)
for t in trades:
    d = t["day"]
    by[d] += t["pnl"]
    cnt[d] += 1
    if t["reason"] == "sl":
        sl[d] += t["pnl"]
for d in sorted(by):
    mark = ""
    if abs(by[d]) > 40 or sl[d] < -20:
        mark = " **"
    print(f"  {d} n={cnt[d]:2} pnl={by[d]:+7.1f} sl_pnl={sl[d]:+6.1f}{mark}")

print("\n=== month reason buckets ===")
rb = defaultdict(lambda: [0, 0.0])
for t in trades:
    rb[t["reason"]][0] += 1
    rb[t["reason"]][1] += t["pnl"]
for r, (n, p) in sorted(rb.items(), key=lambda x: x[1][1]):
    print(f"  {r:16} n={n:3} sum={p:+8.1f}")

print("\n=== entries by |rank_ret| band (base) ===")
bands = [(0, 0.08), (0.08, 0.10), (0.10, 0.12), (0.12, 0.15), (0.15, 9)]
for lo, hi in bands:
    xs = [t for t in trades if t.get("rank_ret") is not None and lo <= abs(t["rank_ret"]) < hi]
    if not xs:
        continue
    wr = sum(1 for t in xs if t["pnl"] > 0) / len(xs)
    print(
        f"  |rr|[{lo:.0%},{hi:.0%}) n={len(xs):3} wr={wr:.0%} "
        f"sum={sum(t['pnl'] for t in xs):+.0f} "
        f"avg={sum(t['pnl'] for t in xs)/len(xs):+.1f}"
    )
