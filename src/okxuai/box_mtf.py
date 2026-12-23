"""Multi-timeframe boxes: 4H structure edges, 1H arming / trading clock.

Build 4H OHLC from 1H (aligned, no look-ahead beyond completed 4H bars),
run structural v2 detection on 4H, then project boxes onto 1H indices.
Optional 1H refine: delay detect until edge-buffer / rejection on 1H.
"""
from __future__ import annotations

from typing import Any, Optional

from .box import Box
from .box_v2 import (
    arm_quality_ok,
    find_swings,
    scan_boxes_v2,
    swing_has_rejection,
    _near,
)


TF_MS = {
    "1H": 3_600_000,
    "4H": 14_400_000,
}


def resample_candles(candles: list[list[str]], *, factor: int = 4) -> list[list[str]]:
    """
    Aggregate contiguous factor bars into higher TF.
    Assumes input is regular 1H (or any fixed bar). Output ts = open of bucket.
    """
    if factor <= 1 or not candles:
        return list(candles)
    out: list[list[str]] = []
    bucket: list[list[str]] = []
    bucket_start: Optional[int] = None
    step = factor  # bars per HTF candle

    for row in candles:
        ts = int(row[0])
        # align to factor*bar using wall clock if 1H→4H
        # For generic: group every `factor` rows after aligning index
        if not bucket:
            # snap start to 4H boundary when factor==4 and bar looks hourly
            bar_ms = TF_MS["1H"]
            bucket_ms = bar_ms * factor
            aligned = (ts // bucket_ms) * bucket_ms
            # if this row isn't at boundary, still start a bucket keyed by aligned
            bucket_start = aligned
            bucket = [row]
            continue
        assert bucket_start is not None
        bar_ms = TF_MS["1H"]
        bucket_ms = bar_ms * factor
        aligned = (ts // bucket_ms) * bucket_ms
        if aligned != bucket_start:
            out.append(_agg(bucket, bucket_start))
            bucket_start = aligned
            bucket = [row]
        else:
            bucket.append(row)
    if bucket and bucket_start is not None:
        out.append(_agg(bucket, bucket_start))
    return out


def _agg(rows: list[list[str]], open_ts: int) -> list[str]:
    o = float(rows[0][1])
    h = max(float(r[2]) for r in rows)
    l = min(float(r[3]) for r in rows)
    c = float(rows[-1][4])
    vol = 0.0
    for r in rows:
        if len(r) > 5:
            try:
                vol += float(r[5])
            except (TypeError, ValueError):
                pass
    return [str(open_ts), str(o), str(h), str(l), str(c), str(vol)]


def _htf_ready_ts(htf_open_ts: int, *, htf_ms: int = TF_MS["4H"]) -> int:
    """Timestamp when HTF candle is fully closed / known."""
    return htf_open_ts + htf_ms


def map_htf_index_to_ltf(
    candles_ltf: list[list[str]],
    candles_htf: list[list[str]],
    i_htf: int,
    *,
    htf_ms: int = TF_MS["4H"],
) -> int:
    """First LTF bar at/after HTF bar close (no look-ahead)."""
    if i_htf < 0:
        return 0
    if i_htf >= len(candles_htf):
        return max(0, len(candles_ltf) - 1)
    ready = _htf_ready_ts(int(candles_htf[i_htf][0]), htf_ms=htf_ms)
    for i, row in enumerate(candles_ltf):
        if int(row[0]) >= ready:
            return i
    return max(0, len(candles_ltf) - 1)


def _refine_detect_1h(
    candles_1h: list[list[str]],
    *,
    start_i: int,
    end_i: int,
    low: float,
    high: float,
    min_edge_buf: float,
    require_reject: bool,
    level_tol: float,
) -> int:
    """Push detect forward on 1H until edge buffer (+ optional reject) holds."""
    width = high - low
    if width <= 0:
        return start_i
    # optional: need a 1H swing rejection near an edge before arming
    swings = find_swings(candles_1h, left=2, right=2)
    for i in range(start_i, min(end_i, len(candles_1h))):
        if not arm_quality_ok(
            candles_1h,
            start_i=start_i,
            i=i,
            res=high,
            sup=low,
            min_edge_buf=min_edge_buf,
            max_atr_ratio=99.0,
            max_recent_range_frac=99.0,
        ):
            continue
        if require_reject:
            confirmed = [s for s in swings if s.i + 2 <= i and s.i >= start_i]
            rej_h = any(
                s.kind == "H"
                and _near(s.price, high, level_tol)
                and swing_has_rejection(candles_1h, s, level=high, tol=level_tol)
                for s in confirmed
            )
            rej_l = any(
                s.kind == "L"
                and _near(s.price, low, level_tol)
                and swing_has_rejection(candles_1h, s, level=low, tol=level_tol)
                for s in confirmed
            )
            if not (rej_h or rej_l):
                # if structure just mapped, allow arm after edge buf alone for first 8h
                if i - start_i < 8 and arm_quality_ok(
                    candles_1h,
                    start_i=start_i,
                    i=i,
                    res=high,
                    sup=low,
                    min_edge_buf=min_edge_buf,
                    max_atr_ratio=99.0,
                    max_recent_range_frac=99.0,
                ):
                    return i
                continue
        return i
    return start_i


def scan_boxes_mtf(
    candles_1h: list[list[str]],
    *,
    htf_factor: int = 4,
    # HTF structure (4H)
    htf_level_tol: float = 12.0,
    htf_min_tests: int = 2,
    htf_max_er: float = 0.50,
    htf_max_width_pct: float = 3.0,
    htf_max_width: float = 80.0,
    htf_require_reject: bool = True,
    htf_min_reject: int = 1,
    htf_min_edge_buf: float = 0.12,
    # LTF refine (1H)
    ltf_refine: bool = True,
    ltf_min_edge_buf: float = 0.18,
    ltf_require_reject: bool = True,
    ltf_level_tol: float = 8.0,
    break_buffer_pct: float = 0.02,
    min_box_bars_1h: int = 8,
    **_kwargs: Any,
) -> list[Box]:
    """
    Detect boxes on resampled HTF, project to 1H bar indices.
    Trading clock is 1H (detect_i / end_i in 1H space).
    """
    if len(candles_1h) < htf_factor * 30:
        return []

    c4 = resample_candles(candles_1h, factor=htf_factor)
    boxes_4h = scan_boxes_v2(
        c4,
        level_tol=htf_level_tol,
        min_tests_each=htf_min_tests,
        max_er=htf_max_er,
        max_width_pct=htf_max_width_pct,
        max_width=htf_max_width,
        break_buffer_pct=break_buffer_pct,
        min_box_bars=max(3, min_box_bars_1h // htf_factor),
        require_reject=htf_require_reject,
        min_reject_each=htf_min_reject,
        observe_bars=0,
        min_pred_life=0.0,
        min_edge_buf=htf_min_edge_buf,
        max_box_atr_ratio=99.0,
        max_recent_range_frac=99.0,
    )

    out: list[Box] = []
    htf_ms = TF_MS["1H"] * htf_factor
    for b4 in boxes_4h:
        start_1h = map_htf_index_to_ltf(candles_1h, c4, b4.start_i, htf_ms=htf_ms)
        # end exclusive on HTF → map last included HTF bar
        end_htf_last = max(b4.start_i, b4.end_i - 1)
        end_1h = map_htf_index_to_ltf(candles_1h, c4, end_htf_last, htf_ms=htf_ms) + 1
        end_1h = min(end_1h, len(candles_1h))

        det_htf = b4.detect_i if b4.detect_i >= 0 else b4.start_i
        det_1h = map_htf_index_to_ltf(candles_1h, c4, det_htf, htf_ms=htf_ms)
        det_1h = max(det_1h, start_1h)

        low = float(b4.init_low or b4.low)
        high = float(b4.init_high or b4.high)
        # Prefer structural bounds at HTF detect (avoid look-ahead from later living expand)
        live_low, live_high = low, high
        # allow HTF living only up to what was known: use final if broken wide else init
        # conservative: stick to init cluster levels
        live_low, live_high = round(low, 1), round(high, 1)

        if ltf_refine:
            det_1h = _refine_detect_1h(
                candles_1h,
                start_i=det_1h,
                end_i=end_1h,
                low=live_low,
                high=live_high,
                min_edge_buf=ltf_min_edge_buf,
                require_reject=ltf_require_reject,
                level_tol=ltf_level_tol,
            )

        if end_1h - start_1h < min_box_bars_1h:
            continue
        if det_1h >= end_1h:
            continue

        # On 1H, tighten break: walk and clip end if 1H breaks HTF edges early
        pad = (live_high - live_low) * break_buffer_pct
        broke = b4.broken
        break_side = b4.break_side
        real_end = end_1h
        for i in range(det_1h, end_1h):
            h, l = float(candles_1h[i][2]), float(candles_1h[i][3])
            if h > live_high + pad:
                broke = True
                break_side = "up"
                real_end = i
                break
            if l < live_low - pad:
                broke = True
                break_side = "down"
                real_end = i
                break
        else:
            real_end = end_1h

        if real_end - start_1h < min_box_bars_1h:
            continue

        out.append(
            Box(
                start_i=start_1h,
                end_i=real_end,
                low=round(live_low, 1),
                high=round(live_high, 1),
                broken=broke,
                break_side=break_side,
                detect_i=det_1h,
                init_low=round(low, 1),
                init_high=round(high, 1),
            )
        )
    return out
