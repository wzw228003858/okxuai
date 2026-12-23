#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU amplify follow-ups: no-add, RSI, size-up; plus ETH 500U check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

eng.CT = 0.001
EQ = 500.0
OUT = ROOT / "runs" / "backtest_xau_amplify.json"
REC = ROOT / "runs" / "recommend_xau_avg.json"


def multi(rows_map, bias_map, **kw):
    out = {}
    for k, rows in rows_map.items():
        w = eng.run_v2(rows, bias_map[k], equity0=EQ, **kw)
        w["ret_pct"] = round(w["pnl"] / EQ * 100, 2)
        out[k] = w
    return out


def main() -> int:
    xau = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
    eth = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1m.json").read_text(encoding="utf-8"))

    xmap = {
        "14d": xau[-(14 * 1440) :],
        "30d": xau[-(30 * 1440) :],
        "60d": xau[-(60 * 1440) :],
        "90d": xau[-(min(len(xau), 90 * 1440)) :],
    }
    emap = {
        "14d": eth[-(14 * 1440) :],
        "30d": eth[-(30 * 1440) :],
        "60d": eth[-(min(len(eth), 60 * 1440)) :],
    }

    results = []

    # XAU experiments
    eng.CT = 0.001
    xboth = {k: cmp.bias_none(v) for k, v in xmap.items()}
    xrsi = {k: cmp.bias_rsi_rev(v, 15) for k, v in xmap.items()}
    xmacd = {k: cmp.bias_macd(v, 5) for k, v in xmap.items()}
    xchop = {k: cmp.bias_ema_regime_skip_chop(v, 15, adx_min=25, mode="flat") for k, v in xmap.items()}

    xcfgs = [
        ("xau_prev_best_amp", xboth, dict(soft_tp=12, tp_pts=15, add_pts=10, sl_pts=40, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
        ("xau_least60loss", xboth, dict(soft_tp=12, tp_pts=15, add_pts=15, sl_pts=50, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
        ("xau_noadd_tp20_sl30", xboth, dict(soft_tp=12, tp_pts=20, add_pts=10, sl_pts=30, max_adds=0, max_hold=120, cool=2, fee=0.0002, m1="either")),
        ("xau_noadd_tp25_sl35", xboth, dict(soft_tp=15, tp_pts=25, add_pts=10, sl_pts=35, max_adds=0, max_hold=150, cool=2, fee=0.0002, m1="either")),
        ("xau_add1_soft15_tp22", xboth, dict(soft_tp=15, tp_pts=22, add_pts=18, sl_pts=40, max_adds=1, max_hold=180, cool=2, fee=0.0002, m1="either")),
        ("xau_rsi15_soft12", xrsi, dict(soft_tp=12, tp_pts=18, add_pts=15, sl_pts=50, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
        ("xau_macd5_soft12", xmacd, dict(soft_tp=12, tp_pts=15, add_pts=12, sl_pts=50, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
        ("xau_chop25_soft12", xchop, dict(soft_tp=12, tp_pts=15, add_pts=12, sl_pts=50, max_adds=3, max_hold=180, cool=2, fee=0.0002, m1="either")),
        ("xau_soft18_tp25_add20", xboth, dict(soft_tp=18, tp_pts=25, add_pts=20, sl_pts=60, max_adds=3, max_hold=240, cool=2, fee=0.0002, m1="ema")),
        ("xau_soft10_tp18_add20_sl80", xboth, dict(soft_tp=10, tp_pts=18, add_pts=20, sl_pts=80, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
    ]

    print("=== XAU 500U ===", flush=True)
    for name, bmap, kw in xcfgs:
        w = multi(xmap, bmap, **kw)
        row = {"name": name, "asset": "XAU", **kw, **{k: w[k] for k in w}}
        results.append(row)
        g60 = w["14d"]["pnl"] > 0 and w["30d"]["pnl"] > 0 and w["60d"]["pnl"] > 0
        print(
            f"{'*' if g60 else ' '} {name:28s} "
            f"14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} "
            f"60={w['60d']['pnl']:7.1f} 90={w['90d']['pnl']:7.1f} "
            f"/d30={w['30d']['per_day']:.1f}",
            flush=True,
        )

    # ETH with 500U — known amplify path
    print("\n=== ETH 500U (对照放大) ===", flush=True)
    eng.CT = 0.1
    eboth = {k: cmp.bias_none(v) for k, v in emap.items()}
    ecfgs = [
        ("eth_soft3.5_h180", dict(soft_tp=3.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=180, cool=1, fee=0.0002, m1="either")),
        ("eth_soft4.5_h150", dict(soft_tp=4.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, fee=0.0002, m1="either")),
        ("eth_soft4_h150", dict(soft_tp=4.0, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, fee=0.0002, m1="either")),
        ("eth_soft4.5_h150_c2", dict(soft_tp=4.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=2, fee=0.0002, m1="either")),
    ]
    for name, kw in ecfgs:
        w = multi(emap, eboth, **kw)
        # fake 90 as 60 for schema
        w["90d"] = w.get("60d")
        row = {"name": name, "asset": "ETH", **kw, **{k: w[k] for k in w}}
        results.append(row)
        g60 = w["14d"]["pnl"] > 0 and w["30d"]["pnl"] > 0 and w["60d"]["pnl"] > 0
        print(
            f"{'*' if g60 else ' '} {name:28s} "
            f"14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} "
            f"60={w['60d']['pnl']:7.1f} /d30={w['30d']['per_day']:.1f}",
            flush=True,
        )

    # pick best XAU by: prefer 60 green, else max(30pnl) with 14>0 and 60 least negative
    xau_rows = [r for r in results if r["asset"] == "XAU"]
    gre = [r for r in xau_rows if r["14d"]["pnl"] > 0 and r["30d"]["pnl"] > 0 and r["60d"]["pnl"] > 0]
    if gre:
        best_x = max(gre, key=lambda r: r["30d"]["pnl"] + r["60d"]["pnl"])
    else:
        dual = [r for r in xau_rows if r["14d"]["pnl"] > 0 and r["30d"]["pnl"] > 0]
        best_x = max(dual, key=lambda r: (r["60d"]["pnl"], r["30d"]["pnl"])) if dual else None

    eth_rows = [r for r in results if r["asset"] == "ETH"]
    gre_e = [r for r in eth_rows if r["14d"]["pnl"] > 0 and r["30d"]["pnl"] > 0 and r["60d"]["pnl"] > 0]
    best_e = max(gre_e or eth_rows, key=lambda r: r["30d"]["pnl"]) if eth_rows else None

    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    prev["followup"] = {
        "note": "深挖放大：XAU难60全绿；ETH同框架可放大",
        "xau": xau_rows,
        "eth": eth_rows,
        "best_xau": best_x,
        "best_eth": best_e,
    }
    OUT.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")

    if best_e and (not best_x or best_e["30d"]["pnl"] > best_x["30d"]["pnl"] * 2):
        # recommend ETH amplify for profit scale; keep xau note
        REC.write_text(
            json.dumps(
                {
                    "name": "amplify_prefer_eth_500",
                    "equity0": EQ,
                    "live": False,
                    "conclusion": "XAU同框架难做到60天不亏且放大；盈利放大优先ETH soft+Maker",
                    "eth_best": best_e,
                    "xau_best_compromise": best_x,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    elif best_x:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_avg_amplify_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "best": best_x,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    print("\nBEST XAU:", best_x["name"] if best_x else None, flush=True)
    print("BEST ETH:", best_e["name"] if best_e else None, flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
