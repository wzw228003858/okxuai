#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep ETH avg-add variants."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import backtest_eth_avg as bt  # noqa: E402

OUT = ROOT / "runs" / "backtest_eth_avg_sweep.json"


def main() -> int:
    rows = json.loads(bt.CACHE.read_text(encoding="utf-8"))
    print("bars", len(rows))
    variants = [
        ("add10_tp5_sl10", 10.0, 5.0, 10.0),
        ("add10_tp5_sl20", 10.0, 5.0, 20.0),
        ("add10_tp5_sl25", 10.0, 5.0, 25.0),
        ("add5_tp5_sl10", 5.0, 5.0, 10.0),
        ("add5_tp5_sl15", 5.0, 5.0, 15.0),
        ("add5_tp5_sl20", 5.0, 5.0, 20.0),
    ]
    report: dict = {"inst": bt.INST, "variants": {}}
    for name, add, tp, sl in variants:
        bt.ADD_PTS, bt.TP_PTS, bt.SL_PTS = add, tp, sl
        w = bt.run_window(rows)
        report["variants"][name] = {
            "add": add,
            "tp": tp,
            "sl": sl,
            "n": w["n_trades"],
            "win": w["win_rate"],
            "pnl": w["pnl"],
            "ret": w["ret_pct"],
            "dd": w["max_dd_pct"],
            "fees": w["fees"],
            "avg_layers": w["avg_layers"],
            "by_exit": w["by_exit"],
            "by_layers": w["by_layers"],
        }
        exits = {k: v["n"] for k, v in w["by_exit"].items()}
        print(
            f"{name}: n={w['n_trades']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U dd={w['max_dd_pct']}% layers={w['avg_layers']} exits={exits}"
        )
        print(f"  layers={w['by_layers']}")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
