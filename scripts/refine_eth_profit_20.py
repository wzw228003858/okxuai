#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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
OUT = ROOT / "runs" / "recommend_eth_avg.json"


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))[-(14 * 1440) :]
    both = cmp.bias_none(rows)
    hits = []

    for soft in (3.5, 4.0, 4.5, 5.0):
        for cool in (1, 2):
            for hold in (120, 150, 180):
                for fee in (0.0002, 0.00025, 0.0003, 0.0005):
                    w = run_v2(
                        rows,
                        both,
                        fee=fee,
                        tp_pts=5,
                        sl_pts=20,
                        max_adds=3,
                        max_hold=hold,
                        cool=cool,
                        m1="either",
                        soft_tp=soft,
                    )
                    if w["per_day"] >= 20 and w["pnl"] > 0:
                        hits.append(
                            {
                                "kind": "soft",
                                "soft": soft,
                                "cool": cool,
                                "hold": hold,
                                "fee": fee,
                                **w,
                            }
                        )

    for cool in (1, 2, 3):
        for hold in (100, 120, 140, 160):
            for m1 in ("ema", "either"):
                for tp, sl in ((5, 20), (5, 18), (6, 20)):
                    for fee in (0.0002, 0.00025, 0.0003):
                        w = run_v2(
                            rows,
                            both,
                            fee=fee,
                            tp_pts=tp,
                            sl_pts=sl,
                            max_adds=3,
                            max_hold=hold,
                            cool=cool,
                            m1=m1,
                        )
                        if w["per_day"] >= 20 and w["pnl"] > 0:
                            hits.append(
                                {
                                    "kind": "base",
                                    "tp": tp,
                                    "sl": sl,
                                    "cool": cool,
                                    "hold": hold,
                                    "fee": fee,
                                    "m1": m1,
                                    **w,
                                }
                            )

    hits.sort(key=lambda x: x["pnl"], reverse=True)
    print(f"hits={len(hits)}", flush=True)
    for h in hits[:15]:
        print(h, flush=True)

    best = hits[0] if hits else None
    if best:
        rec = {
            "name": "eth_avg_profit_20pd",
            "inst_id": "ETH-USDT-SWAP",
            "target": "日均>=20单且回测盈利",
            "best": best,
            "rules": {
                "entry": "1m EMA/动量 either；无高周期过滤（频率优先）",
                "tp": "层止盈5；可加 soft_tp 提前止盈",
                "sl": "满4份才按均价止损",
                "add": "等额补仓，逆势每10点，最多3次；空位可再补",
                "hold": "超时强平",
                "fee_note": "必须 Maker 为主；taker 万5 下难同时满足20单+盈利",
            },
            "params": {
                "add_pts": 10,
                "tp_pts": 5,
                "sl_pts": 20,
                "max_adds": 3,
                "soft_tp": best.get("soft"),
                "max_hold": best.get("hold"),
                "cool": best.get("cool"),
                "m1": best.get("m1", "either"),
                "fee_assume": best.get("fee"),
                "lever": 10,
            },
            "backtest_14d": {
                "pnl": best["pnl"],
                "per_day": best["per_day"],
                "win": best["win"],
                "dd": best["dd"],
            },
            "live": False,
            "alts": hits[1:8],
        }
        OUT.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
