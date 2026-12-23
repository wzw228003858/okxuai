#!/usr/bin/env python3
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from search_xau_orb import make_orb_fast
import search_xau_wide as w
import search_xau_native as base
from search_xau_orb_amplify import make_stack, make_orb_trail

base.CT = 0.001
rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
windows = {
    "14d": rows[-(14 * 1440) :],
    "30d": rows[-(30 * 1440) :],
    "60d": rows[-(60 * 1440) :],
    "90d": rows[-min(len(rows), 90 * 1440) :],
}

def show(name, maker, **sk):
    parts = [name]
    for k, r in windows.items():
        out = base.sim(r, signal_fn=maker(r), **sk)
        parts.append(f"{k}={out['pnl']:6.1f}/dd{out['dd']:.1f}/n{out['n']}")
    print(" ".join(parts), flush=True)

# unlock margin
print("=== margin unlock r=0.05 ===")
for mc in (0.2, 0.35, 0.5, 0.7):
    show(
        f"orb_r05_mc{mc}",
        lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
        max_hold=360, cool=45, risk_frac=0.05, margin_cap=mc,
    )

print("\n=== multi + risk ===")
show(
    "multi_r03",
    lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=18, once_per_day=False),
    max_hold=360, cool=20, risk_frac=0.03, margin_cap=0.5,
)
show(
    "multi_r04",
    lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=18, once_per_day=False),
    max_hold=360, cool=20, risk_frac=0.04, margin_cap=0.5,
)

print("\n=== stack ORB+NY pb ===")
show(
    "stack_r025",
    lambda r: make_stack(
        r,
        orb_kw=dict(sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
        pb_kw=dict(sl_pts=25, rr=2.8, adx_min=22, hours=(12, 21), long_only=True),
    ),
    max_hold=360, cool=25, risk_frac=0.025, margin_cap=0.5,
)
show(
    "stack_r035",
    lambda r: make_stack(
        r,
        orb_kw=dict(sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
        pb_kw=dict(sl_pts=25, rr=2.8, adx_min=22, hours=(12, 21), long_only=True),
    ),
    max_hold=360, cool=25, risk_frac=0.035, margin_cap=0.5,
)

print("\n=== trail ===")
show(
    "trail_r03",
    lambda r: make_orb_trail(r, sl_pts=22, rr=2.0, once=True),
    max_hold=480, cool=45, risk_frac=0.03, margin_cap=0.5,
)

print("\n=== best amplify candidates ===")
show(
    "AMP_orb_r03_rr18",
    lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
    max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5,
)
show(
    "AMP_orb_r03_rr25",
    lambda r: make_orb_fast(r, sl_pts=22, rr=2.5, trade_end=16, once_per_day=True),
    max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5,
)
show(
    "AMP_orb_r05_rr18",
    lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True),
    max_hold=360, cool=45, risk_frac=0.05, margin_cap=0.7,
)
