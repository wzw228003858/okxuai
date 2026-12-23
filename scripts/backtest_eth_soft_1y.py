#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETH soft-avg year backtest @500U Maker."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_soft_1y.json"

eng.CT = 0.1
EQ = 500.0


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"ETH bars={len(rows)} days≈{len(rows)/1440:.1f} eq={EQ} ctVal={eng.CT}", flush=True)

    variants = {
        "soft3.5_h180": dict(
            soft_tp=3.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=180, cool=1, m1="either", fee=0.0002
        ),
        "soft4.5_h150": dict(
            soft_tp=4.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either", fee=0.0002
        ),
        "soft4.0_h150": dict(
            soft_tp=4.0, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either", fee=0.0002
        ),
    }
    windows = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 365)}
    windows["all"] = rows  # ~420d

    report = {"equity0": EQ, "ctVal": eng.CT, "fee": 0.0002, "cache_days": round(len(rows) / 1440, 1), "variants": {}}
    for name, kw in variants.items():
        print(f"\n=== {name} ===", flush=True)
        outs = {}
        for wk, w in windows.items():
            bias = cmp.bias_none(w)
            r = eng.run_v2(w, bias, equity0=EQ, **kw)
            outs[wk] = {
                **r,
                "ret_pct": round(r["pnl"] / EQ * 100, 2),
                "equity1": round(EQ + r["pnl"], 2),
            }
            print(
                f"  {wk:5s} pnl={outs[wk]['pnl']:8.1f} ({outs[wk]['ret_pct']:+6.1f}%) "
                f"/d={outs[wk]['per_day']:5.1f} win={outs[wk]['win']:5.1f}% dd={outs[wk]['dd']:5.1f}% n={outs[wk]['n']}",
                flush=True,
            )
        report["variants"][name] = {"params": kw, "windows": outs}

    # pick year best
    best_name = max(variants, key=lambda n: report["variants"][n]["windows"]["365d"]["pnl"])
    best = report["variants"][best_name]
    report["recommend_1y"] = {
        "name": best_name,
        "params": best["params"],
        "365d": best["windows"]["365d"],
        "all": best["windows"]["all"],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nBEST 1y: {best_name} 365d={best['windows']['365d']['pnl']}U ({best['windows']['365d']['ret_pct']}%)", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
