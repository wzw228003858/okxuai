#!/usr/bin/env python3
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import compare_eth_indicators as cmp
import search_eth_profit_20 as eng

eng.CT = 0.1
rows = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
kw = dict(soft_tp=3.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=180, cool=1, m1="either", fee=0.0002)

print("isolated 30d segments (fresh 500U each) soft3.5_h180", flush=True)
for s in range(14):
    lo, hi = s * 30, (s + 1) * 30
    if hi * 1440 > len(rows):
        break
    end_i = len(rows) - lo * 1440
    start_i = len(rows) - hi * 1440
    # prepend warmup 2d for bias/ema
    warm_start = max(0, start_i - 2 * 1440)
    warm = rows[warm_start:end_i]
    # run on warm but this includes warmup trades — better run only on chunk
    chunk = rows[start_i:end_i]
    bias = cmp.bias_none(chunk)
    r = eng.run_v2(chunk, bias, equity0=500, **kw)
    c0, c1 = float(chunk[0][4]), float(chunk[-1][4])
    mark = "+" if r["pnl"] > 0 else "-"
    print(
        f"  {mark} -{hi:3d}..-{lo:3d}: pnl={r['pnl']:8.1f} /d={r['per_day']:5.1f} "
        f"dd={r['dd']:5.1f}% eth {c0:.0f}->{c1:.0f} ({(c1/c0-1)*100:+.1f}%)",
        flush=True,
    )

print("\ncumulative windows from end soft3.5", flush=True)
for d in (30, 60, 90, 120, 150, 180, 210, 240, 270, 300, 330, 365, 420):
    if d * 1440 > len(rows):
        w = rows
        label = "all"
    else:
        w = rows[-(d * 1440) :]
        label = f"{d}d"
    r = eng.run_v2(w, cmp.bias_none(w), equity0=500, **kw)
    print(f"  {label:5s} pnl={r['pnl']:8.1f} /d={r['per_day']:5.1f} dd={r['dd']:6.1f}% n={r['n']}", flush=True)
