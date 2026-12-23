"""Sideways box (range) detection for XAU swing-in-box trading."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional


@dataclass
class Box:
    start_i: int
    end_i: int  # exclusive while open; last confirmed bar when closed
    low: float
    high: float
    broken: bool = False
    break_side: str = ""  # up|down|wide|""
    # bar index when scanner first confirmed this box (>= start_i)
    detect_i: int = -1
    # bounds at first detect (living box may expand high/low afterward)
    init_low: float = 0.0
    init_high: float = 0.0
    # channel (ascending/descending); 0 slope = flat box
    kind: str = "flat"  # flat|up|down
    slope_low: float = 0.0  # points per bar
    slope_high: float = 0.0
    anchor_i: int = -1  # index where init_low/high apply

    def bounds_at(self, i: int) -> tuple[float, float]:
        """Effective low/high at bar i (channel-aware)."""
        if self.anchor_i < 0 or (abs(self.slope_low) < 1e-12 and abs(self.slope_high) < 1e-12):
            return self.low, self.high
        di = i - self.anchor_i
        lo = self.init_low + self.slope_low * di
        hi = self.init_high + self.slope_high * di
        if hi <= lo:
            return self.low, self.high
        return lo, hi

    @property
    def mid(self) -> float:
        return (self.low + self.high) / 2.0

    @property
    def width(self) -> float:
        return self.high - self.low

    @property
    def width_pct(self) -> float:
        return self.width / self.mid * 100 if self.mid else 0.0

    def contains(self, px: float, buffer_pct: float = 0.0) -> bool:
        pad = self.width * buffer_pct
        return (self.low - pad) <= px <= (self.high + pad)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["mid"] = self.mid
        d["width"] = self.width
        d["width_pct"] = self.width_pct
        if self.detect_i < 0:
            d["detect_i"] = self.start_i
        if not self.init_low and not self.init_high:
            d["init_low"] = self.low
            d["init_high"] = self.high
        if self.anchor_i < 0:
            d["anchor_i"] = self.detect_i if self.detect_i >= 0 else self.start_i
        return d


def prune_overlapping_boxes(
    boxes: list["Box"],
    *,
    min_overlap_bars: int = 2,
    prefer_inner: bool = True,
) -> list["Box"]:
    """Drop time-overlapping boxes.

    Default: prefer nested *inner* (smaller width inside larger) over outer parents.
    Peer overlaps (neither nested): keep longer / alive / earlier-detect.
    """
    if len(boxes) <= 1:
        return list(boxes)

    work = list(boxes)
    if prefer_inner:
        work = drop_outer_containers(work)

    def _span(b: Box) -> tuple[int, int]:
        a = int(b.start_i)
        c = max(int(b.end_i), a + 1)
        return a, c

    def _score(b: Box) -> tuple:
        a, c = _span(b)
        life = c - a
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        # alive first, then longer life, then earlier detect, then *narrower* (inner bias)
        return (0 if b.broken else 1, life, -int(det), -float(b.width))

    kept: list[Box] = []
    for b in sorted(work, key=_score, reverse=True):
        a0, a1 = _span(b)
        clash = False
        for k in kept:
            k0, k1 = _span(k)
            ov = min(a1, k1) - max(a0, k0)
            if ov >= min_overlap_bars:
                clash = True
                break
        if not clash:
            kept.append(b)
    kept.sort(key=lambda b: b.start_i)
    return kept


def box_price_nested(
    inner: "Box",
    outer: "Box",
    *,
    i: Optional[int] = None,
    pad: float = 2.0,
    width_ratio: float = 0.90,
) -> bool:
    """True if inner price range sits inside outer and is meaningfully narrower."""
    idx = int(i) if i is not None else max(int(inner.end_i) - 1, int(inner.start_i))
    ilo, ihi = inner.bounds_at(idx)
    olo, ohi = outer.bounds_at(idx)
    iw = max(0.0, ihi - ilo)
    ow = max(0.0, ohi - olo)
    if ow <= 1e-9 or iw <= 1e-9:
        return False
    if iw >= ow * width_ratio:
        return False
    return ilo >= olo - pad and ihi <= ohi + pad


def _time_overlap_bars(a: "Box", b: "Box") -> int:
    a0, a1 = int(a.start_i), max(int(a.end_i), int(a.start_i) + 1)
    b0, b1 = int(b.start_i), max(int(b.end_i), int(b.start_i) + 1)
    return max(0, min(a1, b1) - max(a0, b0))


def drop_outer_containers(
    boxes: list["Box"],
    *,
    min_overlap_bars: int = 2,
    pad: float = 2.0,
    width_ratio: float = 0.90,
) -> list["Box"]:
    """Remove alive outer boxes that fully contain a smaller alive inner box.

    Used so a large range wrapping a tight box / small channel yields to the inner.
    """
    if len(boxes) <= 1:
        return list(boxes)
    alive = [b for b in boxes if not b.broken]
    drop: set[int] = set()
    for oi, outer in enumerate(alive):
        for inner in alive:
            if inner is outer:
                continue
            if _time_overlap_bars(inner, outer) < min_overlap_bars:
                continue
            # evaluate near the later of the two detect/end points
            i = max(
                int(inner.detect_i if inner.detect_i >= 0 else inner.start_i),
                int(outer.detect_i if outer.detect_i >= 0 else outer.start_i),
                max(int(inner.end_i) - 1, int(inner.start_i)),
                max(int(outer.end_i) - 1, int(outer.start_i)),
            )
            if box_price_nested(inner, outer, i=i, pad=pad, width_ratio=width_ratio):
                drop.add(id(outer))
                break
    return [b for b in boxes if id(b) not in drop]


def _atr(candles: list[list[str]], end_i: int, period: int) -> float:
    """Simple ATR ending at end_i-1 (exclusive end)."""
    if end_i < 2:
        return 0.0
    start = max(1, end_i - period)
    trs = []
    for i in range(start, end_i):
        h, l, prev_c = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    return sum(trs) / len(trs) if trs else 0.0


def _window_er(window: list[list[str]]) -> float:
    """Kaufman efficiency: |net| / path. High = one-way drift."""
    closes = [float(c[4]) for c in window]
    if len(closes) < 2:
        return 1.0
    net = abs(closes[-1] - closes[0])
    path = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    return (net / path) if path > 0 else 1.0


def _mid_crosses(window: list[list[str]], lo: float, hi: float) -> int:
    mid = (lo + hi) / 2.0
    closes = [float(c[4]) for c in window]
    n = 0
    for i in range(1, len(closes)):
        a = closes[i - 1] - mid
        b = closes[i] - mid
        if a == 0 or b == 0 or a * b < 0:
            n += 1
    return n


def _detect_box_window(
    candles: list[list[str]],
    i: int,
    lookback: int,
    *,
    max_width_pct: float,
    min_width_pct: float,
    touch_tol: float,
    min_touches: int,
    atr_short: int,
    atr_long: int,
    max_atr_ratio: float,
    max_er: float = 0.45,
    min_mid_crosses: int = 2,
    max_width: float = 0.0,
) -> Optional[Box]:
    if i < lookback + 2:
        return None
    window = candles[i - lookback : i]
    hi = max(float(c[2]) for c in window)
    lo = min(float(c[3]) for c in window)
    mid = (hi + lo) / 2.0
    if mid <= 0:
        return None
    width = hi - lo
    width_pct = width / mid * 100
    if width_pct > max_width_pct or width_pct < min_width_pct:
        return None
    # absolute amplitude cap (XAU points); 0 = disabled
    if max_width and max_width > 0 and width > max_width:
        return None

    atr_s = _atr(candles, i, atr_short)
    atr_l = _atr(candles, i, max(atr_long, lookback))
    if atr_l > 0 and (atr_s / atr_l) > max_atr_ratio:
        return None

    # reject one-way drift dressed as a range
    if max_er > 0 and _window_er(window) > max_er:
        return None
    if min_mid_crosses > 0 and _mid_crosses(window, lo, hi) < min_mid_crosses:
        return None

    band = width * touch_tol
    up_touches = 0
    dn_touches = 0
    for c in window:
        h, l = float(c[2]), float(c[3])
        if h >= hi - band:
            up_touches += 1
        if l <= lo + band:
            dn_touches += 1
    if up_touches < min_touches or dn_touches < min_touches:
        return None

    return Box(
        start_i=i - lookback,
        end_i=i,
        low=lo,
        high=hi,
        detect_i=i,
        init_low=lo,
        init_high=hi,
    )


def detect_box_at(
    candles: list[list[str]],
    i: int,
    *,
    lookback: int = 48,
    min_lookback: Optional[int] = None,
    max_width_pct: float = 2.5,
    min_width_pct: float = 0.35,
    touch_tol: float = 0.15,
    min_touches: int = 2,
    atr_short: int = 14,
    atr_long: int = 48,
    max_atr_ratio: float = 0.85,
    max_er: float = 0.45,
    min_mid_crosses: int = 2,
    max_width: float = 0.0,
) -> Optional[Box]:
    """
    At bar index i (using history [:i]), decide if a sideways box exists.

    Early discovery: try shorter windows first (min_lookback → lookback).
    Also rejects one-way drifts: high efficiency-ratio or too few mid crosses.
    """
    lo_lb = int(min_lookback) if min_lookback is not None else max(8, lookback // 2)
    lo_lb = max(6, min(lo_lb, lookback))
    for lb in range(lo_lb, lookback + 1):
        hit = _detect_box_window(
            candles,
            i,
            lb,
            max_width_pct=max_width_pct,
            min_width_pct=min_width_pct,
            touch_tol=touch_tol,
            min_touches=min_touches,
            atr_short=min(atr_short, max(5, lb // 2)),
            atr_long=min(atr_long, lb),
            max_atr_ratio=max_atr_ratio,
            max_er=max_er,
            min_mid_crosses=min_mid_crosses,
            max_width=max_width,
        )
        if hit is not None:
            return hit
    return None


def scan_boxes(
    candles: list[list[str]],
    *,
    lookback: int = 48,
    min_lookback: Optional[int] = None,
    max_width_pct: float = 2.5,
    min_width_pct: float = 0.35,
    touch_tol: float = 0.15,
    min_touches: int = 2,
    break_buffer_pct: float = 0.05,
    min_box_bars: int = 8,
    cooldown_bars: int = 4,
    max_er: float = 0.45,
    min_mid_crosses: int = 2,
    max_width: float = 0.0,
    **kwargs: Any,
) -> list[Box]:
    """
    Walk forward: open early, then keep a *living* box whose high/low expand
    with new extremes until breakout (or width cap). Trading uses current bounds.
    """
    lo_lb = int(min_lookback) if min_lookback is not None else max(8, lookback // 2)
    lo_lb = max(6, min(lo_lb, lookback))
    boxes: list[Box] = []
    active: Optional[Box] = None
    i = lo_lb + 2
    n = len(candles)
    while i < n:
        h, l = float(candles[i][2]), float(candles[i][3])

        if active is not None:
            pad = active.width * break_buffer_pct
            # break vs current living bounds
            if h > active.high + pad:
                active.broken = True
                active.break_side = "up"
                active.end_i = i
                if active.end_i - active.start_i >= min_box_bars:
                    boxes.append(active)
                active = None
                i += cooldown_bars
                continue
            if l < active.low - pad:
                active.broken = True
                active.break_side = "down"
                active.end_i = i
                if active.end_i - active.start_i >= min_box_bars:
                    boxes.append(active)
                active = None
                i += cooldown_bars
                continue

            # still inside → expand living high/low so edges stay identifiable while forming
            new_hi = max(active.high, h)
            new_lo = min(active.low, l)
            new_w = new_hi - new_lo
            mid = (new_hi + new_lo) / 2.0
            too_wide_pct = mid > 0 and (new_w / mid * 100) > max_width_pct
            too_wide_abs = max_width > 0 and new_w > max_width
            if too_wide_pct or too_wide_abs:
                # expansion itself became a trend — close as invalid/wide break
                active.broken = True
                active.break_side = "wide"
                active.end_i = i
                if active.end_i - active.start_i >= min_box_bars:
                    boxes.append(active)
                active = None
                i += cooldown_bars
                continue

            active.high = new_hi
            active.low = new_lo
            active.end_i = i + 1
            i += 1
            continue

        cand = detect_box_at(
            candles,
            i,
            lookback=lookback,
            min_lookback=lo_lb,
            max_width_pct=max_width_pct,
            min_width_pct=min_width_pct,
            touch_tol=touch_tol,
            min_touches=min_touches,
            max_er=max_er,
            min_mid_crosses=min_mid_crosses,
            max_width=max_width,
            **kwargs,
        )
        if cand is not None:
            active = cand
            active.detect_i = i
            if not active.init_low and not active.init_high:
                active.init_low = active.low
                active.init_high = active.high
            active.end_i = i + 1
        i += 1

    if active is not None and active.end_i - active.start_i >= min_box_bars:
        active.broken = False
        boxes.append(active)
    return prune_overlapping_boxes(boxes)
