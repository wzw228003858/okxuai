#!/usr/bin/env python3
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from fix_xau_orb_v3 import make_orb_v3
from fix_xau_orb import eval_all, seg_pnl
from diagnose_xau_orb import sim_trades
import search_xau_native as base

base.CT = 0.001
rows = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
windows = {
    "14d": rows[-(14 * 1440) :],
    "30d": rows[-(30 * 1440) :],
    "60d": rows[-(60 * 1440) :],
    "90d": rows[-min(len(rows), 90 * 1440) :],
}

cands = [
    ("v3_amp", dict(sl_pts=22, rr=2.2, side_tf=60, require_tf=True), 360),
    ("v3_bal", dict(sl_pts=22, rr=1.8, side_tf=60, require_tf=True), 360),
    ("v3_stable", dict(sl_pts=22, rr=1.2, side_tf=60, require_tf=True), 360),
    ("v3_stable_h300", dict(sl_pts=22, rr=1.2, side_tf=60, require_tf=True), 300),
    ("old_base", None, 360),
]

from search_xau_orb import make_orb_fast

for name, kw, hold in cands:
    if kw is None:
        maker = lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True)
    else:
        maker = lambda r, kw=kw: make_orb_v3(r, trade_end=16, once_per_day=True, **kw)
    sk = dict(max_hold=hold, cool=45, risk_frac=0.03, margin_cap=0.5)
    outs = eval_all(windows, maker, **sk)
    segs = seg_pnl(rows, maker, **sk)
    bleed = outs["60d"]["pnl"] - outs["90d"]["pnl"]
    print(
        f"{name:16s} 14={outs['14d']['pnl']:7.1f} 30={outs['30d']['pnl']:7.1f} "
        f"60={outs['60d']['pnl']:7.1f} 90={outs['90d']['pnl']:7.1f} "
        f"bleed={bleed:7.1f} dd60={outs['60d']['dd']} "
        f"time%={outs['90d']['why'].get('time',0)/(outs['90d']['n'] or 1)*100:.0f} "
        f"buy/sell={outs['90d']['buy_pnl']:.0f}/{outs['90d']['sell_pnl']:.0f} segs={segs}",
        flush=True,
    )

# write final recommend: prefer v3_bal or v3_stable for robustness
best_name = "v3_bal"
best_kw = dict(sl_pts=22, rr=1.8, side_tf=60, require_tf=True)
best_hold = 360
maker = lambda r: make_orb_v3(r, trade_end=16, once_per_day=True, **best_kw)
sk = dict(max_hold=best_hold, cool=45, risk_frac=0.03, margin_cap=0.5)
outs = eval_all(windows, maker, **sk)
segs = seg_pnl(rows, maker, **sk)

# amp alt
amp_kw = dict(sl_pts=22, rr=2.2, side_tf=60, require_tf=True)
amp_maker = lambda r: make_orb_v3(r, trade_end=16, once_per_day=True, **amp_kw)
amp_outs = eval_all(windows, amp_maker, **sk)
amp_segs = seg_pnl(rows, amp_maker, **sk)

stable_kw = dict(sl_pts=22, rr=1.2, side_tf=60, require_tf=True)
st_maker = lambda r: make_orb_v3(r, trade_end=16, once_per_day=True, **stable_kw)
st_outs = eval_all(windows, st_maker, **sk)
st_segs = seg_pnl(rows, st_maker, **sk)

rec = {
    "name": "xau_london_orb_v3_500",
    "inst_id": "XAU-USDT-SWAP",
    "equity0": 500.0,
    "live": False,
    "diagnosis": {
        "data_only_90d": True,
        "why_90_less_than_60": (
            "旧版无趋势过滤：-90..-60 金价 4722→4327(-8.4%)，多头突破亏约26U；"
            "全样本利润几乎全靠空头；约一半单子超时离场吃掉期望。"
        ),
        "fix": "只做与1H EMA方向一致的突破；保留每日一单+宽止损。",
    },
    "strategy": "london_orb_1h_filter",
    "params": {
        **best_kw,
        "max_hold": best_hold,
        "cool": 45,
        "trade_end_utc": 16,
        "once_per_day": True,
        "orb_utc": [7, 8],
        "risk_frac": 0.03,
        "margin_cap": 0.5,
        "lever": 10,
        "fee": 0.0002,
        "ctVal": 0.001,
    },
    "backtest": {k: outs[k] for k in ("14d", "30d", "60d", "90d")},
    "segments_isolated": segs,
    "bleed_60_minus_90": round(outs["60d"]["pnl"] - outs["90d"]["pnl"], 2),
    "amplify_alt": {
        "params": {**amp_kw, "max_hold": 360, "risk_frac": 0.03, "margin_cap": 0.5},
        "backtest": {k: amp_outs[k] for k in ("14d", "30d", "60d", "90d")},
        "segments": amp_segs,
    },
    "stable_alt_lower_rr": {
        "note": "RR1.2 超时更少",
        "params": {**stable_kw, "max_hold": 360, "risk_frac": 0.03, "margin_cap": 0.5},
        "backtest": {k: st_outs[k] for k in ("14d", "30d", "60d", "90d")},
        "segments": st_segs,
    },
}
(ROOT / "runs/recommend_xau_native.json").write_text(
    json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8"
)
print("wrote recommend", flush=True)
print("PRIMARY bleed", rec["bleed_60_minus_90"], "segs", segs, flush=True)
