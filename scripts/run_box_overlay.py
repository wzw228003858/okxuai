#!/usr/bin/env python3
"""Backtest dense + trend overlay.

  python scripts/run_box_overlay.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_overlay import run_dense_trend_overlay  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def main() -> int:
    rec = {}
    p = RUNS / "recommend_box_overlay.json"
    if p.exists():
        rec = json.loads(p.read_text(encoding="utf-8")).get("params") or {}
    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles[-1][0])
    c = [x for x in candles if int(x[0]) >= end - 365 * 24 * 3600 * 1000]

    def boxes():
        b = scan_boxes_v2(
            c,
            level_tol=float(rec.get("v2_level_tol", 8)),
            min_tests_each=int(rec.get("v2_min_tests", 3)),
            max_er=float(rec.get("v2_max_er", 0.4)),
            max_width_pct=2.5,
            max_width=50,
            require_reject=True,
            min_reject_each=1,
            min_edge_buf=float(rec.get("v2_min_edge_buf", 0.18)),
        )
        return [x for x in b if x.width >= float(rec.get("min_box_width", 20))]

    d = run_box_dense(
        c,
        boxes=boxes(),
        lookback=24,
        step=1,
        take_profit=float(rec.get("take_profit", 10)),
        lever=float(rec.get("lever", 20)),
        margin=float(rec.get("margin", 300)),
        max_lots=int(rec.get("max_dense_lots", 3)),
        edge_frac=float(rec.get("edge_frac", 0.35)),
        bar_minutes=60,
    ).to_dict()
    o = run_dense_trend_overlay(
        c,
        boxes=boxes(),
        take_profit=float(rec.get("take_profit", 10)),
        edge_frac=float(rec.get("edge_frac", 0.35)),
        max_dense_lots=int(rec.get("max_dense_lots", 3)),
        sma_n=int(rec.get("sma_n", 48)),
        min_slope=float(rec.get("min_slope", 0.005)),
        trend_scale=float(rec.get("trend_scale", 0.5)),
        trend_entry_frac=float(rec.get("trend_entry_frac", 0.25)),
        trend_tp_frac=float(rec.get("trend_tp_frac", 0.55)),
        lever=float(rec.get("lever", 20)),
        margin=float(rec.get("margin", 300)),
    ).to_dict()
    out = {
        "dense": {k: d[k] for k in ("ret_pct", "max_dd_pct", "score", "trades", "win_rate")},
        "overlay": {
            k: o[k]
            for k in (
                "ret_pct",
                "max_dd_pct",
                "score",
                "trades",
                "win_rate",
                "dense_trades",
                "trend_trades",
            )
        },
        "delta_pp": round(o["ret_pct"] - d["ret_pct"], 2),
    }
    (RUNS / "box_overlay_backtest_latest.json").write_text(
        json.dumps(out, indent=2), encoding="utf-8"
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
