#!/usr/bin/env python3
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from search_xau_orb import make_orb_fast
import search_xau_native as base

base.CT = 0.001
rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
windows = {
    "14d": rows[-(14 * 1440) :],
    "30d": rows[-(30 * 1440) :],
    "60d": rows[-(60 * 1440) :],
    "90d": rows[-min(len(rows), 90 * 1440) :],
}
print("risk scale ORB sl22 rr1.8 once")
for risk in (0.012, 0.02, 0.03, 0.04, 0.05, 0.08):
    line = [f"r={risk:.3f}"]
    for k, r in windows.items():
        out = base.sim(
            r,
            signal_fn=make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
            max_hold=360,
            cool=45,
            risk_frac=risk,
            margin_cap=0.4,
        )
        line.append(f"{k}={out['pnl']:6.1f}/dd{out['dd']:.1f}")
    print(" ".join(line), flush=True)

print("\nrisk scale ORB sl22 rr2.5 once")
for risk in (0.02, 0.03, 0.04, 0.05):
    line = [f"r={risk:.3f}"]
    for k, r in windows.items():
        out = base.sim(
            r,
            signal_fn=make_orb_fast(r, sl_pts=22, rr=2.5, trade_end=16, once_per_day=True),
            max_hold=360,
            cool=45,
            risk_frac=risk,
            margin_cap=0.4,
        )
        line.append(f"{k}={out['pnl']:6.1f}/dd{out['dd']:.1f}")
    print(" ".join(line), flush=True)
