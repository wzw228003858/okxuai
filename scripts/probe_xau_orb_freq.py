#!/usr/bin/env python3
"""Probe mid-frequency ORB variants for year stability."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from fix_xau_orb_v3 import make_orb_v3
from diagnose_xau_orb import sim_trades
import search_xau_native as base

base.CT = 0.001
rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
wins = {d: rows[-(d * 1440) :] for d in (30, 60, 90, 180, 365)}

def go(name, **kw):
    hold = kw.pop("max_hold", 360)
    cool = kw.pop("cool", 20)
    risk = kw.pop("risk_frac", 0.03)
    parts = [name]
    for d, w in wins.items():
        tr = sim_trades(
            w,
            make_orb_v3(w, **kw),
            max_hold=hold,
            cool=cool,
            risk_frac=risk,
            margin_cap=0.5,
        )
        pnl = sum(t["pnl"] for t in tr)
        pd = len(tr) / (len(w) / 1440)
        parts.append(f"{d}={pnl:7.1f}/d{pd:4.2f}")
    print(" ".join(parts), flush=True)

# once vs multi
for once in (True, False):
    for rr in (1.2, 1.5, 1.8):
        for cool in (5, 15, 45):
            go(
                f"once{int(once)}_rr{rr}_c{cool}",
                sl_pts=22,
                rr=rr,
                trade_end=16,
                once_per_day=once,
                side_tf=60,
                require_tf=True,
                cool=cool,
                max_hold=360,
                risk_frac=0.03,
            )

# session stack: allow more by longer trade window without once
go("once0_te21_rr12", sl_pts=22, rr=1.2, trade_end=21, once_per_day=False, side_tf=60, require_tf=True, cool=10, risk_frac=0.03)
go("once0_te21_rr12_r015", sl_pts=22, rr=1.2, trade_end=21, once_per_day=False, side_tf=60, require_tf=True, cool=10, risk_frac=0.015)
