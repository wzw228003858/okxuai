#!/usr/bin/env python3
"""Tune rising-box variants: trend-filtered flat, rising-rectangle, channel."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import Box  # noqa: E402
from okxuai.box_channel import scan_boxes_channel  # noqa: E402
from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import box_quality_stats, scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def sma(candles, i, n):
    a = max(0, i - n)
    xs = [float(c[4]) for c in candles[a:i]]
    return sum(xs) / len(xs) if xs else float(candles[i][4])


def apply_trend_bias(candles, boxes: list[Box], *, mode: str) -> list[Box]:
    """Tag flat boxes with up/down kind from SMA slope → dense trades one side."""
    out = []
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        if det < 50:
            continue
        s0 = sma(candles, det - 24, 24)
        s1 = sma(candles, det, 24)
        nb = Box(
            start_i=b.start_i,
            end_i=b.end_i,
            low=b.low,
            high=b.high,
            broken=b.broken,
            break_side=b.break_side,
            detect_i=b.detect_i,
            init_low=b.init_low,
            init_high=b.init_high,
            kind=b.kind,
            slope_low=b.slope_low,
            slope_high=b.slope_high,
            anchor_i=b.anchor_i,
        )
        if mode == "up_long":
            if s1 > s0 * 1.0005:  # rising SMA
                nb.kind = "up"  # buy-only
                out.append(nb)
        elif mode == "up_both_in_uptrend":
            if s1 > s0:
                out.append(nb)  # keep both sides but only in uptrend
        elif mode == "down_short":
            if s1 < s0 * 0.9995:
                nb.kind = "down"
                out.append(nb)
        else:
            out.append(nb)
    return out


def rising_rectangles(candles, *, min_slope=0.08, **kw) -> list[Box]:
    """
    Flat-width box whose mid drifts up: support/resistance = mid±half_width,
    mid follows OLS of swing mids (or average of high/low fits).
    Implemented via channel with forced equal width from initial cluster.
    """
    # reuse channel then clamp width constant by resetting slopes equal and
    # re-anchoring width from detect bar
    ch = scan_boxes_channel(candles, kinds=("up",), min_slope=min_slope, **kw)
    out = []
    for b in ch:
        # keep parallel slopes; already equal. OK as rising rectangle if width stable.
        out.append(b)
    return out


def run(candles, boxes, lots=3, min_w=20):
    boxes = [b for b in boxes if b.width >= min_w]
    if len(boxes) < 3:
        return {"n": len(boxes), "error": "few"}
    d = run_box_dense(
        candles,
        boxes=boxes,
        step=1,
        take_profit=10,
        lever=20,
        max_lots=lots,
        edge_frac=0.35,
        fee_rate=0.0002,
        margin=100,
        bar_minutes=60,
    ).to_dict()
    q = box_quality_stats(candles, boxes)
    return {
        "n": len(boxes),
        "ret": round(d["ret_pct"], 2),
        "dd": round(d["max_dd_pct"], 2),
        "score": round(d["score"], 3),
        "tp": d["tp_hits"],
        "sl": d["sl_hits"],
        "wr": round(d["win_rate"], 3),
        "med_after": q.get("med_after"),
    }


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]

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
    results = {
        "flat_both": run(candles, flat),
        "flat_uptrend_long_only": run(candles, apply_trend_bias(candles, flat, mode="up_long"), min_w=20),
        "flat_only_in_uptrend_both": run(
            candles, apply_trend_bias(candles, flat, mode="up_both_in_uptrend"), min_w=20
        ),
        "flat_downtrend_short_only": run(
            candles, apply_trend_bias(candles, flat, mode="down_short"), min_w=20
        ),
    }
    for ms in (0.15, 0.25, 0.4):
        ch = scan_boxes_channel(
            candles,
            kinds=("up",),
            min_slope=ms,
            max_slope=2.0,
            max_slope_diff=0.3,
            max_fit_rms=5.0,
            min_width=15,
            max_width=55,
            min_box_bars=16,
            break_buffer_pct=0.04,
        )
        results[f"channel_up_s{ms}"] = run(candles, ch, min_w=15)

    # combo: flat both + uptrend long-only extras? skip
    path = RUNS / "box_rising_variants_1y.json"
    path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
