#!/usr/bin/env python3
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import compare_eth_indicators as cmp
import search_eth_profit_20 as eng

eng.CT = 0.001
rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
wins = {d: rows[-(d * 1440) :] for d in (30, 60, 90, 180, 365)}
cands = [
    ("soft12_tp15_add15_sl50_a3", dict(soft_tp=12, tp_pts=15, add_pts=15, sl_pts=50, max_adds=3, max_hold=180, cool=1, m1="either", fee=0.0002)),
    ("soft12_tp18_add12_sl55_a2", dict(soft_tp=12, tp_pts=18, add_pts=12, sl_pts=55, max_adds=2, max_hold=150, cool=1, m1="either", fee=0.0002)),
    ("noadd_tp15_sl40", dict(soft_tp=None, tp_pts=15, add_pts=12, sl_pts=40, max_adds=0, max_hold=120, cool=1, m1="either", fee=0.0002)),
    ("soft10_tp14_add10_sl45_a1", dict(soft_tp=10, tp_pts=14, add_pts=10, sl_pts=45, max_adds=1, max_hold=120, cool=1, m1="ema", fee=0.0002)),
    ("soft14_tp18_add15_sl60_a3", dict(soft_tp=14, tp_pts=18, add_pts=15, sl_pts=60, max_adds=3, max_hold=180, cool=2, m1="either", fee=0.0002)),
]
for bk in ("none", "1h"):
    print("BIAS", bk, flush=True)
    for name, kw in cands:
        parts = [name]
        for d, w in wins.items():
            b = cmp.bias_none(w) if bk == "none" else cmp.bias_ema_regime(w, 60)
            r = eng.run_v2(w, b, equity0=500, **kw)
            parts.append(f"{d}={r['pnl']:7.1f}/d{r['per_day']:4.1f}")
        print(" ".join(parts), flush=True)
