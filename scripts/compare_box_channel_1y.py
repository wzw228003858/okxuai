#!/usr/bin/env python3
"""Backtest ascending/descending channel boxes vs flat v2.1 (1y)."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_channel import merge_boxes_prefer_nonoverlap, scan_boxes_channel  # noqa: E402
from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import box_quality_stats, scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def brief(d: dict) -> dict:
    return {
        "ret_pct": round(d["ret_pct"], 2),
        "max_dd_pct": round(d["max_dd_pct"], 2),
        "score": round(d["score"], 3),
        "trades": d["trades"],
        "tp_hits": d["tp_hits"],
        "sl_hits": d["sl_hits"],
        "win_rate": round(d.get("win_rate", 0), 3),
        "boxes_seen": d["boxes_seen"],
        "boxes_traded": d["boxes_traded"],
        "equity1": round(d["equity1"], 2),
    }


def trade(candles, boxes, *, lots=3, edge=0.35, min_w=12.0):
    boxes = [b for b in boxes if b.width >= min_w]
    return brief(
        run_box_dense(
            candles,
            boxes=boxes,
            step=1.0,
            take_profit=10.0,
            lever=20.0,
            max_lots=lots,
            edge_frac=edge,
            fee_rate=0.0002,
            margin=100.0,
            bar_minutes=60,
            max_width_pct=3.0,
        ).to_dict()
    )


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    t0 = time.time()

    flat = scan_boxes_v2(
        candles,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=True,
        min_reject_each=1,
        min_edge_buf=0.18,
    )
    base = {
        "quality": box_quality_stats(candles, flat),
        "dense": trade(candles, flat, lots=3, min_w=20),
    }

    rows = []
    grid = list(
        itertools.product(
            [0.12, 0.20, 0.35],  # min_slope
            [1.5, 2.5],  # max_slope
            [0.25, 0.40],  # max_slope_diff
            [5.0, 8.0],  # max_fit_rms
            [("up",), ("up", "down")],
            [3],  # lots
        )
    )
    for min_s, max_s, sdiff, rms, kinds, lots in grid:
        ch = scan_boxes_channel(
            candles,
            min_slope=min_s,
            max_slope=max_s,
            max_slope_diff=sdiff,
            max_fit_rms=rms,
            kinds=kinds,
            min_width=12,
            max_width=70,
        )
        if len(ch) < 3:
            continue
        d = trade(candles, ch, lots=lots, edge=0.35, min_w=12)
        q = box_quality_stats(candles, ch)
        n_up = sum(1 for b in ch if b.kind == "up")
        rows.append(
            {
                "min_slope": min_s,
                "max_slope": max_s,
                "max_slope_diff": sdiff,
                "max_fit_rms": rms,
                "kinds": list(kinds),
                "n_up": n_up,
                "n_down": len(ch) - n_up,
                "quality": q,
                "dense": d,
                "mode": "channel_only",
            }
        )
        # merge with flat
        merged = merge_boxes_prefer_nonoverlap(flat, ch)
        dm = trade(candles, merged, lots=lots, edge=0.35, min_w=12)
        qm = box_quality_stats(candles, merged)
        rows.append(
            {
                "min_slope": min_s,
                "max_slope": max_s,
                "max_slope_diff": sdiff,
                "max_fit_rms": rms,
                "kinds": list(kinds),
                "n_up": n_up,
                "n_down": len(ch) - n_up,
                "quality": qm,
                "dense": dm,
                "mode": "flat+channel",
                "n_merged": len(merged),
            }
        )

    rows.sort(key=lambda r: (r["dense"]["score"], r["dense"]["ret_pct"]), reverse=True)
    best_ch = next((r for r in rows if r["mode"] == "channel_only"), None)
    best_mix = next((r for r in rows if r["mode"] == "flat+channel"), None)
    improved = [r for r in rows if r["dense"]["score"] > base["dense"]["score"]]

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - t0, 1),
        "baseline_flat_v21": base,
        "n": len(rows),
        "top": rows[:12],
        "best_channel_only": best_ch,
        "best_flat_plus_channel": best_mix,
        "improved_n": len(improved),
        "recommend": improved[0] if improved else best_mix or best_ch,
    }
    path = RUNS / "box_channel_compare_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} n={len(rows)} {out['elapsed_s']}s")
    print("BASE", base)
    print("BEST_CH", best_ch)
    print("BEST_MIX", best_mix)
    print("RECOMMEND", out["recommend"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
