#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import make_orb_fast
import search_xau_native as base
import search_xau_wide as w

rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
windows = {k: rows[-min(len(rows), d * 1440) :] for k, d in [("14d", 14), ("30d", 30), ("60d", 60), ("90d", 90)]}

cands = [
    ("orb25_1.8", dict(sl_pts=25, rr=1.8, trade_end=16, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb25_2.5", dict(sl_pts=25, rr=2.5, trade_end=16, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb25_3.5", dict(sl_pts=25, rr=3.5, trade_end=16, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb20_2.0", dict(sl_pts=20, rr=2.0, trade_end=16, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb25_1.8_L", dict(sl_pts=25, rr=1.8, trade_end=16, once_per_day=False, long_only=True), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb25_1.8_once", dict(sl_pts=25, rr=1.8, trade_end=16, once_per_day=True, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb28_1.8", dict(sl_pts=28, rr=1.8, trade_end=16, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
    ("orb25_1.8_te18", dict(sl_pts=25, rr=1.8, trade_end=18, once_per_day=False, long_only=False), dict(max_hold=360, cool=45, risk_frac=0.012)),
]

for name, mk, sk in cands:
    parts = [name]
    for k, r in windows.items():
        out = base.sim(r, signal_fn=make_orb_fast(r, **mk), **sk)
        parts.append(f"{k}={out['pnl']:6.1f}(n{out['n']} w{out['win']})")
    print(" ".join(parts), flush=True)

parts = ["pb_long"]
for k, r in windows.items():
    out = base.sim(
        r,
        signal_fn=w.make_htf_pullback(r, sl_pts=25, rr=2.8, adx_min=22, hours=(12, 21), long_only=True),
        max_hold=360,
        cool=30,
        risk_frac=0.012,
    )
    parts.append(f"{k}={out['pnl']:6.1f}(n{out['n']} w{out['win']})")
print(" ".join(parts), flush=True)
