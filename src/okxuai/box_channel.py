"""Ascending / descending channel boxes (上涨/下跌箱体).

Horizontal v2 finds flat ranges. Channels find parallel sloping rails:
  up   = higher lows + higher highs (buy dips near rising support)
  down = lower highs + lower lows (sell rallies near falling resistance)
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from .box import Box, prune_overlapping_boxes
from .box_v2 import find_swings

ChannelKind = Literal["up", "down"]


def _fit_line(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """OLS: y = slope * x + intercept."""
    n = len(xs)
    if n < 2:
        return 0.0, ys[0] if ys else 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var < 1e-12:
        return 0.0, my
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = cov / var
    intercept = my - slope * mx
    return slope, intercept


def _line_y(slope: float, intercept: float, x: float) -> float:
    return slope * x + intercept


def _residual_rms(xs: list[float], ys: list[float], slope: float, intercept: float) -> float:
    if not xs:
        return 1e9
    se = sum((_line_y(slope, intercept, x) - y) ** 2 for x, y in zip(xs, ys))
    return (se / len(xs)) ** 0.5


def scan_boxes_channel(
    candles: list[list[str]],
    *,
    swing_left: int = 2,
    swing_right: int = 2,
    lookback_swings: int = 10,
    min_pivots_each: int = 3,
    # slope in points per 1H bar
    min_slope: float = 0.15,  # ~0.15pt/h ≈ slow grind; filter flat
    max_slope: float = 2.5,  # too steep = trend not channel
    max_slope_diff: float = 0.35,  # |s_high - s_low| parallelism
    max_fit_rms: float = 6.0,  # fit quality (points)
    min_width: float = 12.0,
    max_width: float = 70.0,
    max_width_pct: float = 2.8,
    break_buffer_pct: float = 0.03,
    min_box_bars: int = 12,
    cooldown_bars: int = 4,
    min_edge_buf: float = 0.15,
    kinds: tuple[str, ...] = ("up",),
    # trading bias baked into kind for downstream
    **_kwargs: Any,
) -> list[Box]:
    """
    Walk forward; arm a channel when recent swing lows/highs fit parallel rails.
    Bounds at bar i: low(i)=s_lo*i+b_lo, high(i)=s_hi*i+b_hi (stored via slope+anchor).
    """
    n = len(candles)
    if n < 40:
        return []
    swings = find_swings(candles, left=swing_left, right=swing_right)
    boxes: list[Box] = []
    active: Optional[Box] = None
    i = swing_left + swing_right + 5

    def _close(i_brk: int, side: str) -> None:
        nonlocal active
        assert active is not None
        lo, hi = active.bounds_at(i_brk)
        active.low, active.high = round(lo, 1), round(hi, 1)
        active.broken = True
        active.break_side = side
        active.end_i = i_brk
        if active.end_i - active.start_i >= min_box_bars:
            boxes.append(active)
        active = None

    while i < n:
        h, l, c = float(candles[i][2]), float(candles[i][3]), float(candles[i][4])
        confirmed = [s for s in swings if s.i + swing_right <= i]

        if active is not None:
            lo, hi = active.bounds_at(i)
            width = hi - lo
            pad = width * break_buffer_pct
            # update living display bounds
            active.low, active.high = round(lo, 1), round(hi, 1)
            if h > hi + pad:
                _close(i, "up")
                i += cooldown_bars
                continue
            if l < lo - pad:
                _close(i, "down")
                i += cooldown_bars
                continue
            # width blow-up (rails diverging too much already constrained at arm)
            mid = (hi + lo) / 2.0
            if mid > 0 and width / mid * 100 > max_width_pct * 1.15:
                _close(i, "wide")
                i += cooldown_bars
                continue
            active.end_i = i + 1
            i += 1
            continue

        recent = confirmed[-lookback_swings:]
        lows = [(s.i, s.price) for s in recent if s.kind == "L"]
        highs = [(s.i, s.price) for s in recent if s.kind == "H"]
        if len(lows) < min_pivots_each or len(highs) < min_pivots_each:
            i += 1
            continue

        xs_l = [float(p[0]) for p in lows]
        ys_l = [p[1] for p in lows]
        xs_h = [float(p[0]) for p in highs]
        ys_h = [p[1] for p in highs]
        s_lo, b_lo = _fit_line(xs_l, ys_l)
        s_hi, b_hi = _fit_line(xs_h, ys_h)

        # force near-parallel: average slope, re-fit intercepts
        if abs(s_lo - s_hi) > max_slope_diff:
            i += 1
            continue
        s = 0.5 * (s_lo + s_hi)
        # damp + hard cap (reject crash legs masquerading as channels)
        s *= 0.90
        if abs(s) > 0.55:
            i += 1
            continue
        # recompute intercepts with locked slope: b = mean(y - s*x)
        b_lo = sum(y - s * x for x, y in zip(xs_l, ys_l)) / len(xs_l)
        b_hi = sum(y - s * x for x, y in zip(xs_h, ys_h)) / len(xs_h)
        if b_hi <= b_lo:
            i += 1
            continue

        rms_l = _residual_rms(xs_l, ys_l, s, b_lo)
        rms_h = _residual_rms(xs_h, ys_h, s, b_hi)
        if rms_l > max_fit_rms or rms_h > max_fit_rms:
            i += 1
            continue

        # widen envelope ~10% for OOS containment
        mid_b = 0.5 * (b_lo + b_hi)
        half = 0.5 * (b_hi - b_lo) * 1.10
        b_lo = mid_b - half
        b_hi = mid_b + half

        kind: Optional[str] = None
        if s >= min_slope and s <= max_slope and "up" in kinds:
            kind = "up"
        elif s <= -min_slope and s >= -max_slope and "down" in kinds:
            kind = "down"
        if kind is None:
            i += 1
            continue

        lo_i = _line_y(s, b_lo, float(i))
        hi_i = _line_y(s, b_hi, float(i))
        width = hi_i - lo_i
        mid = (hi_i + lo_i) / 2.0
        if width < min_width or width > max_width:
            i += 1
            continue
        if mid > 0 and width / mid * 100 > max_width_pct:
            i += 1
            continue

        # must be inside with edge buffer
        if hi_i <= lo_i:
            i += 1
            continue
        dist = min(hi_i - c, c - lo_i) / width
        if dist < min_edge_buf or c > hi_i or c < lo_i:
            i += 1
            continue

        # both rails tested recently (pivots exist — already required)
        start_i = min(int(xs_l[0]), int(xs_h[0]))
        # convert to init_low/high at anchor=i with slopes
        # low(i)= s*i + b_lo  => init_low at anchor i is lo_i, slope_low=s
        active = Box(
            start_i=start_i,
            end_i=i + 1,
            low=round(lo_i, 1),
            high=round(hi_i, 1),
            detect_i=i,
            init_low=round(lo_i, 1),
            init_high=round(hi_i, 1),
            kind=kind,
            slope_low=s,
            slope_high=s,
            anchor_i=i,
        )
        i += 1

    if active is not None and active.end_i - active.start_i >= min_box_bars:
        lo, hi = active.bounds_at(active.end_i - 1)
        active.low, active.high = round(lo, 1), round(hi, 1)
        active.broken = False
        boxes.append(active)
    return prune_overlapping_boxes(boxes)


def merge_boxes_prefer_nonoverlap(
    primary: list[Box],
    secondary: list[Box],
) -> list[Box]:
    """Keep primary; add secondary boxes that don't overlap primary tradeable span."""
    out = list(primary)
    for b in secondary:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        overlap = False
        for p in primary:
            pd = p.detect_i if p.detect_i >= 0 else p.start_i
            if not (b.end_i <= pd or p.end_i <= det):
                overlap = True
                break
        if not overlap:
            out.append(b)
    out.sort(key=lambda x: x.detect_i if x.detect_i >= 0 else x.start_i)
    return out


def _sma_close(candles: list[list[str]], i: int, n: int) -> float:
    a = max(0, i - n)
    xs = [float(c[4]) for c in candles[a:i]]
    return sum(xs) / len(xs) if xs else float(candles[min(i, len(candles) - 1)][4])


def apply_box_bias(candles: list[list[str]], boxes: list[Box], bias: str) -> list[Box]:
    """Filter/tag boxes for rising/falling market context."""
    bias = (bias or "none").lower()
    if bias in ("", "none"):
        return boxes
    out: list[Box] = []
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        if det < 50 or det >= len(candles):
            continue
        s0 = _sma_close(candles, det - 24, 24)
        s1 = _sma_close(candles, det, 24)
        rising = s1 > s0 * 1.0003
        falling = s1 < s0 * 0.9997
        if bias == "up_long":
            if not rising:
                continue
            b.kind = "up"
            out.append(b)
        elif bias == "down_short":
            if not falling:
                continue
            b.kind = "down"
            out.append(b)
        elif bias == "uptrend_only":
            if rising:
                out.append(b)
        else:
            out.append(b)
    return out
