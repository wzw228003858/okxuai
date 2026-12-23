#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU 500U backtest of ETH-proven profit configs (14d + 30d)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_profit_500.json"

# OKX XAU-USDT-SWAP
eng.CT = 0.001
EQUITY0 = 500.0


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"xau bars={len(all_rows)} days={len(all_rows)/1440:.1f}", flush=True)
    print(f"px {all_rows[-1][4]} ctVal={eng.CT} equity0={EQUITY0}", flush=True)

    configs = [
        # ETH 一月最优及相近
        {"name": "soft4.5_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 4.5},
        {"name": "soft4_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 4.0},
        {"name": "soft3.5_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft3.5_c1_h180_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft4_c2_h120_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 120, "cool": 2, "m1": "either", "soft_tp": 4.0},
        {"name": "soft3.5_fee3", "fee": 0.0003, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft3.5_taker", "fee": 0.0005, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        # XAU 点值更大：把 TP/soft/add 放大一档
        {"name": "xau_soft7_tp8_add15_h150", "fee": 0.0002, "tp_pts": 8, "sl_pts": 30, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 7.0, "add_pts": 15.0},
        {"name": "xau_soft10_tp12_add20_h150", "fee": 0.0002, "tp_pts": 12, "sl_pts": 40, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 10.0, "add_pts": 20.0},
        {"name": "xau_soft6_tp8_add12_h180", "fee": 0.0002, "tp_pts": 8, "sl_pts": 25, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 6.0, "add_pts": 12.0},
    ]

    report = {"inst": "XAU-USDT-SWAP", "equity0": EQUITY0, "ctVal": eng.CT, "windows": {}}

    for win_name, n_bars in [("14d", 14 * 1440), ("30d", 30 * 1440), ("60d", 60 * 1440)]:
        rows = all_rows[-n_bars:] if n_bars < len(all_rows) else all_rows
        both = cmp.bias_none(rows)
        print(f"\n=== {win_name} bars={len(rows)} ===", flush=True)
        results = []
        for cfg in configs:
            kw = {k: v for k, v in cfg.items() if k not in ("name", "add_pts")}
            add_pts = cfg.get("add_pts", 10.0)
            w = eng.run_v2(rows, both, equity0=EQUITY0, add_pts=add_pts, **kw)
            # ret on 500
            row = {
                **cfg,
                **w,
                "ret_pct": round(w["pnl"] / EQUITY0 * 100, 2),
                "equity1": round(EQUITY0 + w["pnl"], 2),
            }
            results.append(row)
            print(
                f"{cfg['name']:36s} pnl={w['pnl']:8.2f}U ({row['ret_pct']:+6.1f}%) "
                f"/d={w['per_day']:5.1f} win={w['win']:5.1f}% dd={w['dd']:5.1f}% n={w['n']}",
                flush=True,
            )
        results.sort(key=lambda x: x["pnl"], reverse=True)
        report["windows"][win_name] = {
            "n_bars": len(rows),
            "ranked": results,
            "best": results[0],
        }

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== 30d best ===", flush=True)
    for r in report["windows"]["30d"]["ranked"][:5]:
        print(f"  {r['pnl']:8.2f}U  /d={r['per_day']:5.1f}  {r['name']}", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
