#!/usr/bin/env python3
"""Compare baseline trend-box vs floating-profit pullback pyramid."""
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
MARGIN = 300.0
LEVER = 20.0


def brief(d: dict) -> dict:
    keys = [
        "ret_pct",
        "max_dd_pct",
        "score",
        "trades",
        "tp_hits",
        "sl_hits",
        "win_rate",
        "boxes_traded",
        "pyramid_adds",
        "breakout_adds",
        "avg_hold_bars",
        "equity1",
    ]
    out = {}
    for k in keys:
        v = d.get(k, 0)
        out[k] = round(v, 3) if isinstance(v, float) else v
    return out


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    t0 = time.time()

    base = run_box_trend(
        candles,
        pyramid=False,
        max_lots=1,
        entry_frac=0.25,
        tp_frac=0.45,
        sma_n=48,
        min_box_width=18,
        lever=LEVER,
        margin=MARGIN,
        use_hard_tp=True,
    ).to_dict()

    rows = []
    # Hybrid: hard TP until float arms, then pullback add + trail
    for trig, pb, scale, lots, trail_a, trail_g, brk_add in itertools.product(
        [0.25, 0.35, 0.50],
        [0.10, 0.15, 0.22],
        [0.5, 0.7],
        [2, 3],
        [0.55, 0.75],
        [0.22, 0.32],
        [False, True],
    ):
        d = run_box_trend(
            candles,
            pyramid=True,
            max_lots=lots,
            entry_frac=0.25,
            tp_frac=0.45,
            sma_n=48,
            min_box_width=18,
            lever=LEVER,
            margin=MARGIN,
            pyramid_trigger_frac=trig,
            pyramid_pullback_frac=pb,
            pyramid_scale=scale,
            trail_activate_frac=trail_a,
            trail_gap_frac=trail_g,
            ride_breakout=True,
            breakout_add=brk_add,
            use_hard_tp=True,
        ).to_dict()
        # require real pyramid activity; skip dead configs
        if int(d.get("pyramid_adds") or 0) + int(d.get("breakout_adds") or 0) < 1:
            continue
        rows.append(
            {
                "pyramid_trigger_frac": trig,
                "pyramid_pullback_frac": pb,
                "pyramid_scale": scale,
                "max_lots": lots,
                "trail_activate_frac": trail_a,
                "trail_gap_frac": trail_g,
                "breakout_add": brk_add,
                **brief(d),
            }
        )

    if not rows:
        print("BASE", json.dumps(brief(base), ensure_ascii=False))
        print("NO_PYRAMID_ROWS")
        return 1

    # prefer score, then ret; prefer not much worse DD than baseline*1.5
    rows.sort(key=lambda r: (r["score"], r["ret_pct"], -r["max_dd_pct"]), reverse=True)
    best = rows[0]
    use_pyramid = best["score"] >= base["score"] * 0.95 and best["ret_pct"] >= base["ret_pct"] * 0.85

    rec_params = {
        "strategy": "box_trend",
        "pyramid": bool(use_pyramid),
        "entry_frac": 0.25,
        "tp_frac": 0.45,
        "sma_n": 48,
        "min_box_width": 18.0,
        "lever": LEVER,
        "margin": MARGIN,
        "max_lots": best["max_lots"] if use_pyramid else 1,
        "pyramid_trigger_frac": best["pyramid_trigger_frac"],
        "pyramid_pullback_frac": best["pyramid_pullback_frac"],
        "pyramid_scale": best["pyramid_scale"],
        "trail_gap_frac": best["trail_gap_frac"],
        "trail_activate_frac": best["trail_activate_frac"],
        "ride_breakout": True,
        "breakout_add": best["breakout_add"] if use_pyramid else False,
            "use_hard_tp": True,
        "v2_level_tol": 8.0,
        "v2_min_tests": 3,
        "v2_max_er": 0.4,
        "v2_min_edge_buf": 0.18,
    }
    rec = {
        "params": rec_params,
        "backtest_1y": best if use_pyramid else brief(base),
        "baseline_no_pyramid": brief(base),
        "best_pyramid": best,
        "pyramid_selected": use_pyramid,
        "note": (
            "Trend-box floating-profit pullback pyramid + ride with-trend breakout; "
            "separate from dense. Selected only if near/better than baseline score."
        ),
    }
    (RUNS / "recommend_box_trend.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    out = {
        "elapsed_s": round(time.time() - t0, 1),
        "baseline": brief(base),
        "top": rows[:15],
        "recommend": rec,
    }
    (RUNS / "box_trend_pyramid_1y.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("BASE", json.dumps(brief(base), ensure_ascii=False))
    print("BEST_PYR", json.dumps(best, ensure_ascii=False))
    print("SELECTED_PYRAMID", use_pyramid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
