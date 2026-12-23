#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Retest profitable configs on 1-month ETH window."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
from search_eth_profit_20 import run_v2  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_profit_1m.json"


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    rows = all_rows[-(30 * 1440) :]
    print(f"bars={len(rows)} (~{len(rows)/1440:.1f}d)", flush=True)
    both = cmp.bias_none(rows)

    # From refine hits + nearby alts
    configs = [
        {"name": "best_soft3.5_c1_h180_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft4.5_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 4.5},
        {"name": "soft3.5_c1_h180_fee2.5", "fee": 0.00025, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft3.5_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft3.5_c1_h180_fee3", "fee": 0.0003, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        {"name": "soft4_c1_h150_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 150, "cool": 1, "m1": "either", "soft_tp": 4.0},
        {"name": "base_c3_h100_ema_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 100, "cool": 3, "m1": "ema", "soft_tp": None},
        {"name": "base_c2_h120_ema_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 120, "cool": 2, "m1": "ema", "soft_tp": None},
        {"name": "base_c2_h120_sl18_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 18, "max_adds": 3, "max_hold": 120, "cool": 2, "m1": "ema", "soft_tp": None},
        {"name": "soft4_c2_h120_maker", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 120, "cool": 2, "m1": "either", "soft_tp": 4.0},
        # stress: taker
        {"name": "best_soft3.5_taker", "fee": 0.0005, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 1, "m1": "either", "soft_tp": 3.5},
        # 14d baseline maker hold180 cool3 (was +10 on 14d)
        {"name": "old_baseline_maker_h180_c3", "fee": 0.0002, "tp_pts": 5, "sl_pts": 20, "max_adds": 3, "max_hold": 180, "cool": 3, "m1": "ema", "soft_tp": None},
    ]

    results = []
    for cfg in configs:
        kw = {k: v for k, v in cfg.items() if k != "name"}
        w = run_v2(rows, both, **kw)
        row = {**cfg, **w}
        results.append(row)
        print(
            f"{cfg['name']:32s} pnl={w['pnl']:8.2f}U  /d={w['per_day']:5.1f}  "
            f"win={w['win']:5.1f}%  dd={w['dd']:5.1f}%  n={w['n']}",
            flush=True,
        )

    results.sort(key=lambda x: x["pnl"], reverse=True)
    report = {
        "window": "last_30d",
        "n_bars": len(rows),
        "n_days": round(len(rows) / 1440, 2),
        "ranked": results,
        "best": results[0] if results else None,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== ranked ===", flush=True)
    for r in results:
        print(f"  {r['pnl']:8.2f}U  /d={r['per_day']:5.1f}  {r['name']}", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
