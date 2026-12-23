#!/usr/bin/env python3
"""Compare dense vs new strategies (overlay + Asia ORB) on XAU 1H.

  python scripts/compare_new_strategies_1y.py
"""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.asia_orb import run_asia_orb  # noqa: E402
from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_overlay import run_dense_trend_overlay  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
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
        "win_rate",
        "tp_hits",
        "sl_hits",
        "equity1",
        "dense_trades",
        "trend_trades",
        "traded_sessions",
        "fee_paid",
    ]
    out = {}
    for k in keys:
        if k not in d:
            continue
        v = d[k]
        out[k] = round(v, 2) if isinstance(v, float) else v
    return out


def main() -> int:
    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    c = [x for x in candles if int(x[0]) >= start]

    boxes = scan_boxes_v2(
        c,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=True,
        min_reject_each=1,
        min_edge_buf=0.18,
    )
    boxes = [b for b in boxes if b.width >= 20]

    dense = run_box_dense(
        c,
        boxes=boxes,
        lookback=24,
        step=1,
        take_profit=10,
        lever=LEVER,
        margin=MARGIN,
        max_lots=3,
        edge_frac=0.35,
        bar_minutes=60,
    ).to_dict()
    print("DENSE", brief(dense))

    # overlay sweep
    ov_rows = []
    for scale, slope, tef, ttf in itertools.product(
        [0.25, 0.35, 0.5], [0.005, 0.008], [0.25, 0.3], [0.45, 0.55]
    ):
        # fresh boxes (tag mutates kind)
        bb = scan_boxes_v2(
            c,
            level_tol=8,
            min_tests_each=3,
            max_er=0.4,
            max_width_pct=2.5,
            max_width=50,
            require_reject=True,
            min_reject_each=1,
            min_edge_buf=0.18,
        )
        bb = [b for b in bb if b.width >= 20]
        r = run_dense_trend_overlay(
            c,
            boxes=bb,
            take_profit=10,
            edge_frac=0.35,
            max_dense_lots=3,
            sma_n=48,
            min_slope=slope,
            trend_scale=scale,
            trend_entry_frac=tef,
            trend_tp_frac=ttf,
            lever=LEVER,
            margin=MARGIN,
        ).to_dict()
        ov_rows.append(
            {
                "trend_scale": scale,
                "min_slope": slope,
                "trend_entry_frac": tef,
                "trend_tp_frac": ttf,
                **brief(r),
            }
        )
    ov_rows.sort(key=lambda x: (x["score"], x["ret_pct"]), reverse=True)
    print("OVERLAY_BEST", ov_rows[0])

    # asia orb sweep
    orb_rows = []
    for tp_r, sl_at, mn, mx, conf in itertools.product(
        [1.0, 1.2, 1.5, 2.0],
        ["mid", "opposite"],
        [6.0, 8.0, 12.0],
        [35.0, 45.0, 60.0],
        [True, False],
    ):
        r = run_asia_orb(
            c,
            tp_r=tp_r,
            sl_at=sl_at,
            min_range=mn,
            max_range=mx,
            confirm_close=conf,
            lever=LEVER,
            margin=MARGIN,
            slippage_pts=0.2,
            break_fee_rate=0.0005,
        ).to_dict()
        if r["trades"] < 20:
            continue
        orb_rows.append(
            {
                "tp_r": tp_r,
                "sl_at": sl_at,
                "min_range": mn,
                "max_range": mx,
                "confirm_close": conf,
                **brief(r),
            }
        )
    orb_rows.sort(key=lambda x: (x["score"], x["ret_pct"]), reverse=True)
    print("ORB_BEST", orb_rows[0] if orb_rows else None)

    # portfolio estimate: 70% dense + 30% best orb (independent margins)
    best_ov = ov_rows[0]
    best_orb = orb_rows[0] if orb_rows else None
    port = None
    if best_orb:
        # approximate: weighted return / weighted DD (conservative max DD)
        w_d, w_o = 0.7, 0.3
        port = {
            "weights": {"dense": w_d, "asia_orb": w_o},
            "ret_pct": round(w_d * dense["ret_pct"] + w_o * best_orb["ret_pct"], 2),
            "max_dd_pct": round(max(dense["max_dd_pct"], best_orb["max_dd_pct"]), 2),
            "note": "Independent books weighted; not simultaneous shared-margin sim",
        }
        port["score"] = round(port["ret_pct"] / max(port["max_dd_pct"], 0.01), 2)
        print("PORT_70_30", port)

    # also stress dense for reference
    stress = run_box_dense(
        c,
        boxes=boxes,
        lookback=24,
        step=1,
        take_profit=10,
        lever=LEVER,
        margin=MARGIN,
        max_lots=3,
        edge_frac=0.35,
        bar_minutes=60,
        slippage_pts=0.3,
        break_fee_rate=0.0005,
        break_fill="adverse",
        max_fills_per_bar=2,
    ).to_dict()

    out = {
        "dense": brief(dense),
        "dense_stress_full": brief(stress),
        "overlay_best": best_ov,
        "overlay_top5": ov_rows[:5],
        "asia_orb_best": best_orb,
        "asia_orb_top5": orb_rows[:5],
        "portfolio_70dense_30orb": port,
        "beats_dense": {
            "overlay": best_ov["ret_pct"] > dense["ret_pct"] and best_ov["score"] >= dense["score"] * 0.95,
            "orb": bool(best_orb) and best_orb["score"] > dense["score"],
            "overlay_ret_delta_pp": round(best_ov["ret_pct"] - dense["ret_pct"], 2),
        },
    }
    path = RUNS / "compare_new_strategies_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")

    # recommend overlay only if it helps
    if out["beats_dense"]["overlay"] or best_ov["ret_pct"] >= dense["ret_pct"] - 5:
        rec = {
            "params": {
                "strategy": "dense_trend_overlay",
                **{k: best_ov[k] for k in ("trend_scale", "min_slope", "trend_entry_frac", "trend_tp_frac")},
                "take_profit": 10.0,
                "edge_frac": 0.35,
                "max_dense_lots": 3,
                "sma_n": 48,
                "lever": LEVER,
                "margin": MARGIN,
            },
            "backtest_1y": best_ov,
            "dense_baseline_1y": brief(dense),
            "asia_orb_best_1y": best_orb,
            "note": "Overlay keeps full dense; adds small SMA trend swing. Asia ORB is separate complement.",
        }
        (RUNS / "recommend_box_overlay.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")

    print("saved", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
