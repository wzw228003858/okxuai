#!/usr/bin/env python3
"""Compare scalp param variants on 1m history."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import backtest_xau_scalp as bt  # noqa: E402

WINDOWS = {
    "3d": 3 * 24 * 60,
    "7d": 7 * 24 * 60,
    "14d": 14 * 24 * 60,
    "30d": 30 * 24 * 60,
}


def run_variant(name: str, raw: list, params: dict) -> dict:
    print(f"\n=== {name} ===")
    out = {"params": params, "windows": {}}
    for wname, n in WINDOWS.items():
        w = bt.run_window(raw[-n:], params)
        out["windows"][wname] = {
            k: w[k]
            for k in (
                "n_trades",
                "win_rate",
                "pnl",
                "ret_pct",
                "max_dd_pct",
                "fees",
                "exits",
                "avg_pnl",
                "equity1",
            )
        }
        print(
            f"{wname}: trades={w['n_trades']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U ret={w['ret_pct']}% dd={w['max_dd_pct']}% "
            f"exits={w['exits']} fees={w['fees']}"
        )
    return out


def main() -> int:
    raw = json.loads(bt.DATA.read_text(encoding="utf-8"))
    base = bt.load_params()

    # A: current recommend + taker (realistic if limit doesn't rest)
    a = dict(base)
    a["use_taker"] = True

    # B: taker-viable TP (must cover ~2*px*0.0005)
    b = dict(base)
    b.update(
        {
            "use_taker": True,
            "take_profit": 5.5,
            "sl_atr_mult": 0.7,
            "cooldown_bars": 20,
            "max_hold_bars": 5,
            "min_strength": 0.6,
        }
    )

    # C: maker + short TP (only if orders truly rest as maker)
    c = dict(base)
    c.update({"use_taker": False, "maker_fee": 0.0002})

    report = {
        "A_current_taker": run_variant("A current short-TP @ taker", raw, a),
        "B_taker_viable_tp": run_variant("B wider TP @ taker", raw, b),
        "C_maker_short_tp": run_variant("C short-TP @ maker", raw, c),
        "verdict": (
            "短TP在taker下数学上常负期望：单笔TP毛利≈点数*ctVal*张，"
            "常小于往返taker费。要赚钱要么真吃到maker，要么加大TP/减少无效时间止损单。"
        ),
    }
    path = ROOT / "runs" / "backtest_xau_scalp.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
