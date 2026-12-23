#!/usr/bin/env python3
"""Quick probes: HTF-filtered low-risk ETH add configs for year stability."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import compare_eth_indicators as cmp
import search_eth_profit_20 as eng

eng.CT = 0.1
rows = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
wins = {d: rows[-(d * 1440) :] for d in (30, 60, 90, 180, 365)}

def run(tag, bias_kind, **kw):
    parts = [tag]
    for d, w in wins.items():
        if bias_kind == "none":
            b = cmp.bias_none(w)
        elif bias_kind == "1h":
            b = cmp.bias_ema_regime(w, 60)
        elif bias_kind == "1h_chop":
            b = cmp.bias_ema_regime_skip_chop(w, 60, adx_min=18, mode="flat")
        elif bias_kind == "15m_chop":
            b = cmp.bias_ema_regime_skip_chop(w, 15, adx_min=20, mode="flat")
        elif bias_kind == "4h":
            b = cmp.bias_ema_regime(w, 240)
        else:
            b = cmp.bias_dual_ema_align(w)
        r = eng.run_v2(w, b, equity0=500, fee=0.0002, **kw)
        parts.append(f"{d}={r['pnl']:7.1f}/dd{r['dd']:4.1f}/d{r['per_day']:4.1f}")
    print(" ".join(parts), flush=True)

base = dict(tp_pts=5, add_pts=10, sl_pts=25, max_hold=180, cool=3, m1="ema")
# fewer adds + HTF
for bias in ("1h", "1h_chop", "4h", "15m_chop", "dual"):
    for soft in (3.5, 4.5, 5.0):
        for adds in (1, 2):
            for risk in (0.005, 0.008):
                run(
                    f"{bias}_s{soft}_a{adds}_r{risk}",
                    bias,
                    soft_tp=soft,
                    max_adds=adds,
                    risk_frac=risk,
                    margin_cap_frac=0.1,
                    **base,
                )

# wider add spacing
run("1h_soft4_add15_sl40_a2", "1h", soft_tp=4.0, tp_pts=6, add_pts=15, sl_pts=40, max_adds=2, max_hold=200, cool=3, m1="ema", risk_frac=0.005, margin_cap_frac=0.1)
run("4h_soft5_add20_sl50_a1", "4h", soft_tp=5.0, tp_pts=8, add_pts=20, sl_pts=50, max_adds=1, max_hold=240, cool=5, m1="ema", risk_frac=0.005, margin_cap_frac=0.08)
run("1hchop_soft45_add12_sl30_a2", "1h_chop", soft_tp=4.5, tp_pts=6, add_pts=12, sl_pts=30, max_adds=2, max_hold=180, cool=3, m1="either", risk_frac=0.005, margin_cap_frac=0.1)
