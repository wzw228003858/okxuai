#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused compare: 金叉后只多 / 死叉后只空 vs 无过滤 vs 交叉后短窗口。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_eth_avg_slot as bt  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402

OUT = ROOT / "runs" / "backtest_eth_chop_filter.json"

bt.ADD_PTS, bt.TP_PTS, bt.SL_PTS = 10.0, 5.0, 20.0
bt.MAX_ADDS, bt.COOL_BARS = 3, 3


def m1_trigger_both(candles, bias, *, _base=bt.m1_trigger):
    if len(candles) < 20:
        return "flat"
    closes = [float(c[4]) for c in candles]
    ef, es = _ema(closes, 5), _ema(closes, 13)
    c0, c1 = closes[-1], closes[-2]
    if bias == "both":
        if ef[-1] >= es[-1] and c0 >= c1:
            return "buy"
        if ef[-1] <= es[-1] and c0 <= c1:
            return "sell"
        return "flat"
    return _base(candles, bias)


def main() -> int:
    rows = json.loads(bt.CACHE.read_text(encoding="utf-8"))
    # 与此前 eth 回测对齐：最近 14 天
    rows = rows[-(14 * 1440) :]
    print("bars", len(rows), "(last 14d)")
    bt.m1_trigger = m1_trigger_both  # type: ignore

    variants = [
        ("A_两边都能开_无金叉过滤", cmp.bias_none),
        ("B_15m金叉整段_含横盘", lambda c: cmp.bias_ema_regime(c, 15)),
        ("C_15m金叉_横盘不开", lambda c: cmp.bias_ema_regime_skip_chop(c, 15, mode="flat")),
        ("D_15m金叉_横盘不翻向", lambda c: cmp.bias_ema_regime_skip_chop(c, 15, mode="hold")),
        ("E_5m金叉_横盘不开", lambda c: cmp.bias_ema_regime_skip_chop(c, 5, mode="flat")),
        ("F_5m金叉_横盘不翻向", lambda c: cmp.bias_ema_regime_skip_chop(c, 5, mode="hold")),
        ("G_15m_ADX25更严横盘不开", lambda c: cmp.bias_ema_regime_skip_chop(c, 15, adx_min=25.0, mode="flat")),
        ("H_5m_MACD整段", lambda c: cmp.bias_macd(c, 5)),
    ]

    rows_out = []
    for name, builder in variants:
        bias = builder(rows)
        w = bt.run_window(rows, h1_bias=bias)
        row = {
            "name": name,
            "n": w["n_trades"],
            "per_day": w["trades_per_day"],
            "win": w["win_rate"],
            "pnl": w["pnl"],
            "dd": w["max_dd_pct"],
            "by_exit": {k: {"n": v["n"], "pnl": v["pnl"]} for k, v in w["by_exit"].items()},
        }
        rows_out.append(row)
        print(
            f"{name}: n={row['n']} /d={row['per_day']} win={row['win']}% "
            f"pnl={row['pnl']}U dd={row['dd']}%"
        )

    rows_out.sort(key=lambda x: x["pnl"], reverse=True)
    OUT.write_text(
        json.dumps({"ranked": rows_out, "fixed": "add10 tp5 sl20 hold180"}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
