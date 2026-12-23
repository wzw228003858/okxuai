#!/usr/bin/env python3
"""Sweep box_trend with tp_frac (width-based TP)."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_trend import run_box_trend  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    t0 = time.time()
    rows = []
    for ef, tf, lots, sma, mw in itertools.product(
        [0.25, 0.35, 0.45],
        [0.35, 0.45, 0.55, 0.70],
        [1, 2],
        [24, 48],
        [18.0, 22.0],
    ):
        d = run_box_trend(
            candles,
            entry_frac=ef,
            tp_frac=tf,
            max_lots_per_box=lots,
            sma_n=sma,
            min_box_width=mw,
            lever=20,
            rail_buffer=1.0,
            margin=100,
        ).to_dict()
        rows.append(
            {
                "entry_frac": ef,
                "tp_frac": tf,
                "max_lots_per_box": lots,
                "sma_n": sma,
                "min_box_width": mw,
                "ret_pct": round(d["ret_pct"], 2),
                "max_dd_pct": round(d["max_dd_pct"], 2),
                "score": round(d["score"], 3),
                "trades": d["trades"],
                "tp_hits": d["tp_hits"],
                "sl_hits": d["sl_hits"],
                "win_rate": round(d["win_rate"], 3),
                "n_up": d["n_up_boxes"],
                "n_down": d["n_down_boxes"],
                "avg_hold": round(d["avg_hold_bars"], 2),
            }
        )
    rows.sort(key=lambda r: (r["score"], r["ret_pct"]), reverse=True)
    best = rows[0]
    rec = {
        "params": {
            "strategy": "box_trend",
            "detector": "v2",
            "entry_frac": best["entry_frac"],
            "tp_frac": best["tp_frac"],
            "max_lots_per_box": best["max_lots_per_box"],
            "sma_n": best["sma_n"],
            "min_box_width": best["min_box_width"],
            "lever": 20.0,
            "rail_buffer": 1.0,
            "v2_level_tol": 8.0,
            "v2_min_tests": 3,
            "v2_max_er": 0.4,
            "v2_min_edge_buf": 0.18,
            "v2_require_reject": True,
            "v2_min_reject": 1,
        },
        "backtest_1y": best,
        "note": "Dedicated trend-box: up→long near support, down→short near resistance; TP=width*tp_frac. Separate from dense friction.",
    }
    (RUNS / "recommend_box_trend.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    out = {
        "elapsed_s": round(time.time() - t0, 1),
        "n": len(rows),
        "top": rows[:15],
        "recommend": rec,
    }
    (RUNS / "box_trend_compare_1y.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(best, ensure_ascii=False))
    print("top3", json.dumps(rows[:3], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
