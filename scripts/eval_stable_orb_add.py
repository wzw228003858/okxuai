#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused XAU ORB + limited 补仓: year windows + segment check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb_add import sim_orb_add  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_stable_orb_add.json"
REC = ROOT / "runs" / "recommend_stable_add.json"
EQ = 500.0


def segs(rows, days=30):
    n = days * 1440
    out = []
    for k in range(0, len(rows) // n):
        chunk = rows[-(k + 1) * n : None if k == 0 else -k * n]
        if len(chunk) < n // 2:
            continue
        out.append((f"-{(k+1)*days}..{-k*days if k else 0}", chunk))
    return list(reversed(out))


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    wins = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 270, 365)}
    print(f"days≈{len(rows)/1440:.1f}", flush=True)

    cfgs = [
        ("baseline_no_add", dict(sl_pts=22, rr=1.2, add_pts=99, max_adds=0, soft_rr=None, risk_frac=0.03)),
        ("add1_ap12_rr12", dict(sl_pts=22, rr=1.2, add_pts=12, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap15_rr12", dict(sl_pts=22, rr=1.2, add_pts=15, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap18_rr12", dict(sl_pts=22, rr=1.2, add_pts=18, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap22_rr12", dict(sl_pts=22, rr=1.2, add_pts=22, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap15_rr15", dict(sl_pts=22, rr=1.5, add_pts=15, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap15_rr12_srr08", dict(sl_pts=22, rr=1.2, add_pts=15, max_adds=1, soft_rr=0.8, risk_frac=0.03)),
        ("add1_ap15_rr12_r02", dict(sl_pts=22, rr=1.2, add_pts=15, max_adds=1, soft_rr=None, risk_frac=0.02)),
        ("add2_ap15_rr12", dict(sl_pts=22, rr=1.2, add_pts=15, max_adds=2, soft_rr=None, risk_frac=0.03)),
        ("add2_ap18_rr12", dict(sl_pts=22, rr=1.2, add_pts=18, max_adds=2, soft_rr=None, risk_frac=0.02)),
        ("add1_ap12_rr18", dict(sl_pts=22, rr=1.8, add_pts=12, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap10_rr12_sl25", dict(sl_pts=25, rr=1.2, add_pts=10, max_adds=1, soft_rr=None, risk_frac=0.03)),
        ("add1_ap20_rr12_sl28", dict(sl_pts=28, rr=1.2, add_pts=20, max_adds=1, soft_rr=None, risk_frac=0.025)),
    ]

    ranked = []
    for name, kw in cfgs:
        outs = {k: sim_orb_add(w, **kw) for k, w in wins.items()}
        g365 = all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d", "365d"))
        g180 = all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d"))
        # 30d segments over year
        green = 0
        total = 0
        weak = []
        for label, chunk in segs(wins["365d"], 30):
            r = sim_orb_add(chunk, **kw)
            total += 1
            if r["pnl"] > 0:
                green += 1
            else:
                weak.append(f"{label}:{r['pnl']:.0f}")
        row = {
            "name": name,
            "params": kw,
            "windows": outs,
            "g365": g365,
            "g180": g180,
            "segs_green": f"{green}/{total}",
            "weak": weak[:6],
        }
        ranked.append(row)
        print(
            f"g365={g365} 14={outs['14d']['pnl']:7.1f} 30={outs['30d']['pnl']:7.1f} "
            f"60={outs['60d']['pnl']:7.1f} 180={outs['180d']['pnl']:7.1f} "
            f"365={outs['365d']['pnl']:7.1f} dd={outs['365d']['dd']:5.1f} "
            f"segs={green}/{total}  {name}",
            flush=True,
        )

    ranked.sort(
        key=lambda r: (r["g365"], r["g180"], r["windows"]["365d"]["pnl"], -r["windows"]["365d"]["dd"]),
        reverse=True,
    )
    OUT.write_text(json.dumps({"ranked": ranked}, ensure_ascii=False, indent=2), encoding="utf-8")

    best_add = next((r for r in ranked if r["g365"] and r["params"]["max_adds"] > 0), None)
    best_any = next((r for r in ranked if r["g365"]), ranked[0])
    pick = best_add or best_any
    rec = {
        "name": "stable_add_500",
        "live": False,
        "equity0": EQ,
        "inst_id": "XAU-USDT-SWAP",
        "strategy": "london_orb_1h_filter_with_add" if pick["params"]["max_adds"] > 0 else "london_orb_1h_filter",
        "allows_adds": pick["params"]["max_adds"] > 0,
        "no_daily_quota": True,
        "params": {
            **pick["params"],
            "side_tf": 60,
            "require_tf": True,
            "max_hold": 360,
            "cool": 45,
            "margin_cap": 0.5,
            "trade_end_utc": 16,
            "once_per_day": True,
            "orb_utc": [7, 8],
            "lever": 10,
            "fee": 0.0002,
            "ctVal": 0.001,
        },
        "backtest": pick["windows"],
        "segs_green": pick["segs_green"],
        "weak_segments": pick["weak"],
        "found_add_year_green": bool(best_add),
        "note": (
            "带补仓且14+30+60+180+365全绿"
            if best_add
            else "未找到优于/等同基准的全绿补仓；回退无补仓 ORB 或次优补仓（见 note_detail）"
        ),
        "note_detail": {
            "best_pick": pick["name"],
            "baseline_365": next(r["windows"]["365d"] for r in ranked if r["name"] == "baseline_no_add"),
            "eth_soft_add": "先前1年搜索：短窗绿、满年爆；本轮ETH全绿补仓仍为0（见 search_stable_add 进度）",
        },
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nPICK", pick["name"], "g365=", pick["g365"], "adds=", pick["params"]["max_adds"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
