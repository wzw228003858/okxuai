"""Box v2.1: structural swings + rejection quality + life gate + observe arm.

v2   = swing cluster edges, N tests each side → tradeable.
v2.1 = tests must show wick/close rejection; optional observe bars inside;
       heuristic remaining-life score must clear min_pred_life before arming.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Optional

from .box import Box, prune_overlapping_boxes

SwingKind = Literal["H", "L"]


@dataclass
class Swing:
    i: int
    kind: SwingKind
    price: float


def find_swings(
    candles: list[list[str]],
    *,
    left: int = 2,
    right: int = 2,
    end_i: Optional[int] = None,
) -> list[Swing]:
    """Confirmed fractal swings up to end_i (exclusive of unconfirmed right bars)."""
    n = len(candles) if end_i is None else min(end_i, len(candles))
    out: list[Swing] = []
    last = n - right - 1
    for i in range(left, last + 1):
        hi = float(candles[i][2])
        lo = float(candles[i][3])
        is_h = True
        is_l = True
        for j in range(i - left, i + right + 1):
            if j == i:
                continue
            if float(candles[j][2]) > hi:
                is_h = False
            if float(candles[j][3]) < lo:
                is_l = False
            if not is_h and not is_l:
                break
        if is_h:
            out.append(Swing(i=i, kind="H", price=hi))
        if is_l:
            out.append(Swing(i=i, kind="L", price=lo))
    return out


def _cluster_level(prices: list[float], *, tol: float) -> Optional[float]:
    if len(prices) < 2:
        return None
    prices = sorted(prices)
    best: list[float] = []
    for a in prices:
        group = [p for p in prices if abs(p - a) <= tol]
        if len(group) > len(best):
            best = group
    if len(best) < 2:
        return None
    return sum(best) / len(best)


def _near(px: float, level: float, tol: float) -> bool:
    return abs(px - level) <= tol


def _atr(candles: list[list[str]], end_i: int, period: int) -> float:
    if end_i < 2:
        return 0.0
    start = max(1, end_i - period)
    trs = []
    for i in range(start, end_i):
        h, l, prev_c = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    return sum(trs) / len(trs) if trs else 0.0


def _window_er(candles: list[list[str]], a: int, b: int) -> float:
    window = candles[a:b]
    if len(window) < 3:
        return 1.0
    closes = [float(c[4]) for c in window]
    net = abs(closes[-1] - closes[0])
    path = sum(abs(closes[j] - closes[j - 1]) for j in range(1, len(closes)))
    return (net / path) if path > 0 else 1.0


def _mid_crosses(candles: list[list[str]], a: int, b: int, mid: float) -> int:
    closes = [float(c[4]) for c in candles[a:b]]
    n = 0
    for j in range(1, len(closes)):
        x, y = closes[j - 1] - mid, closes[j] - mid
        if x == 0 or y == 0 or x * y < 0:
            n += 1
    return n


def swing_has_rejection(
    candles: list[list[str]],
    swing: Swing,
    *,
    level: float,
    tol: float,
) -> bool:
    """True if swing bar shows wick rejection (close back off the extreme toward box)."""
    i = swing.i
    if i < 0 or i >= len(candles):
        return False
    h, l, c = float(candles[i][2]), float(candles[i][3]), float(candles[i][4])
    rng = max(h - l, 1e-6)
    if swing.kind == "H":
        # closed in lower 60% of bar and not hanging above resistance
        closed_off = c <= h - 0.35 * rng
        back_inside = c <= level + tol
        return closed_off and back_inside and _near(h, level, tol * 1.25)
    closed_off = c >= l + 0.35 * rng
    back_inside = c >= level - tol
    return closed_off and back_inside and _near(l, level, tol * 1.25)


def arm_quality_ok(
    candles: list[list[str]],
    *,
    start_i: int,
    i: int,
    res: float,
    sup: float,
    min_edge_buf: float = 0.22,
    max_atr_ratio: float = 0.95,
    max_recent_range_frac: float = 0.70,
    recent_bars: int = 4,
) -> bool:
    """
    Gates with empirical link to remaining life / cleaner entries:
      - price not hugging an edge (avoid arming into imminent break)
      - short ATR not expanding vs longer ATR
      - last few bars not already spanning most of the box
    """
    width = res - sup
    if width <= 1e-9:
        return False
    c = float(candles[i][4])
    dist = min(res - c, c - sup) / width
    if dist < min_edge_buf:
        return False
    atr_s = _atr(candles, i, 6)
    atr_l = _atr(candles, i, 24)
    if atr_l > 1e-9 and (atr_s / atr_l) > max_atr_ratio:
        return False
    w = candles[max(start_i, i - recent_bars) : i]
    if len(w) >= 2:
        rh = max(float(x[2]) for x in w)
        rl = min(float(x[3]) for x in w)
        if (rh - rl) / width > max_recent_range_frac:
            return False
    return True


def predict_remaining_life(
    candles: list[list[str]],
    *,
    start_i: int,
    i: int,
    res: float,
    sup: float,
    n_rej_res: int,
    n_rej_sup: int,
    n_tests_res: int,
    n_tests_sup: int,
) -> float:
    """
    Compatibility score used as soft rank; prefer arm_quality_ok for hard gates.
    Higher ≈ slightly better historical remaining-life odds.
    """
    width = max(res - sup, 1e-6)
    mid = (res + sup) / 2.0
    er = _window_er(candles, start_i, i)
    atr_s = _atr(candles, i, 6)
    atr_l = _atr(candles, i, 24)
    atr_ratio = (atr_s / atr_l) if atr_l > 1e-9 else 1.0
    c = float(candles[i][4])
    dist = min(res - c, c - sup) / width
    w = candles[max(start_i, i - 4) : i]
    rr = 1.0
    if len(w) >= 2:
        rh = max(float(x[2]) for x in w)
        rl = min(float(x[3]) for x in w)
        rr = (rh - rl) / width

    score = 0.0
    score += 12.0 * dist  # edge buffer (weak +corr / strong trade quality)
    score += 6.0 * max(0.0, 1.0 - atr_ratio)
    score += 5.0 * max(0.0, 1.0 - rr)
    score += 1.5 * min(n_rej_res, 3) + 1.5 * min(n_rej_sup, 3)
    score += 0.5 * min(n_tests_res, 4) + 0.5 * min(n_tests_sup, 4)
    # mild ER term (in-sample +corr among already-filtered boxes)
    score += 4.0 * min(max(er, 0.0), 0.45)
    score += 2.0 if width >= 24 else (1.0 if width >= 20 else 0.0)
    return max(0.0, score)


def scan_boxes_v2(
    candles: list[list[str]],
    *,
    swing_left: int = 2,
    swing_right: int = 2,
    level_tol: float = 8.0,
    max_width_pct: float = 2.5,
    min_width_pct: float = 0.35,
    max_width: float = 50.0,
    max_er: float = 0.40,
    min_tests_each: int = 2,
    break_buffer_pct: float = 0.02,
    min_box_bars: int = 8,
    cooldown_bars: int = 4,
    lookback_swings: int = 12,
    max_arm_lag: int = 6,
    # v2.1 gates
    require_reject: bool = True,
    min_reject_each: int = 1,
    observe_bars: int = 0,
    min_pred_life: float = 0.0,  # soft score floor; 0 disables
    min_edge_buf: float = 0.18,  # close distance to nearest edge / width
    max_box_atr_ratio: float = 99.0,  # off unless tightened
    max_recent_range_frac: float = 99.0,  # off unless tightened
    **_kwargs: Any,
) -> list[Box]:
    """
    Walk forward with confirmed swings.

    Tradeable when structure + (optional) rejection counts + life score +
    observe_bars still inside. Living expand only on swing retests near edges.
    """
    n = len(candles)
    boxes: list[Box] = []
    active: Optional[Box] = None
    # pending candidate waiting out observe_bars
    pending: Optional[dict[str, Any]] = None

    all_swings = find_swings(candles, left=swing_left, right=swing_right)

    def _close_active(i_brk: int, side: str) -> None:
        nonlocal active
        assert active is not None
        active.broken = True
        active.break_side = side
        active.end_i = i_brk
        if active.end_i - active.start_i >= min_box_bars:
            boxes.append(active)
        active = None

    i = swing_left + swing_right + 2
    while i < n:
        h, l = float(candles[i][2]), float(candles[i][3])
        cpx = float(candles[i][4])
        confirmed = [s for s in all_swings if s.i + swing_right <= i]

        # --- active living box ---
        if active is not None:
            pad = active.width * break_buffer_pct
            if h > active.high + pad:
                _close_active(i, "up")
                pending = None
                i += cooldown_bars
                continue
            if l < active.low - pad:
                _close_active(i, "down")
                pending = None
                i += cooldown_bars
                continue

            fresh = [s for s in confirmed if s.i == i - swing_right]
            nh, nl = active.high, active.low
            for s in fresh:
                if s.kind == "H" and _near(s.price, active.high, level_tol):
                    nh = max(nh, s.price)
                elif s.kind == "L" and _near(s.price, active.low, level_tol):
                    nl = min(nl, s.price)
            nw = nh - nl
            mid = (nh + nl) / 2.0
            if mid > 0 and (nw / mid * 100) > max_width_pct:
                _close_active(i, "wide")
                pending = None
                i += cooldown_bars
                continue
            if max_width > 0 and nw > max_width:
                _close_active(i, "wide")
                pending = None
                i += cooldown_bars
                continue
            active.high, active.low = nh, nl
            active.end_i = i + 1
            i += 1
            continue

        # --- pending observe ---
        if pending is not None:
            res = float(pending["res"])
            sup = float(pending["sup"])
            width = res - sup
            pad = width * break_buffer_pct
            if h > res + pad or l < sup - pad:
                pending = None
                i += 1
                continue
            # still inside
            if i - int(pending["ready_i"]) >= observe_bars:
                # final life check on observe window
                if not arm_quality_ok(
                    candles,
                    start_i=int(pending["start_i"]),
                    i=i,
                    res=res,
                    sup=sup,
                    min_edge_buf=min_edge_buf,
                    max_atr_ratio=max_box_atr_ratio,
                    max_recent_range_frac=max_recent_range_frac,
                ):
                    pending = None
                    i += 1
                    continue
                life = predict_remaining_life(
                    candles,
                    start_i=int(pending["start_i"]),
                    i=i,
                    res=res,
                    sup=sup,
                    n_rej_res=int(pending["n_rej_res"]),
                    n_rej_sup=int(pending["n_rej_sup"]),
                    n_tests_res=int(pending["n_tests_res"]),
                    n_tests_sup=int(pending["n_tests_sup"]),
                )
                if min_pred_life > 0 and life < min_pred_life:
                    pending = None
                    i += 1
                    continue
                if cpx > res + pad or cpx < sup - pad:
                    pending = None
                    i += 1
                    continue
                active = Box(
                    start_i=int(pending["start_i"]),
                    end_i=i + 1,
                    low=round(sup, 1),
                    high=round(res, 1),
                    detect_i=i,
                    init_low=round(sup, 1),
                    init_high=round(res, 1),
                )
                pending = None
            i += 1
            continue

        # --- form candidate structure ---
        recent = confirmed[-lookback_swings:]
        highs = [s.price for s in recent if s.kind == "H"]
        lows = [s.price for s in recent if s.kind == "L"]
        res = _cluster_level(highs, tol=level_tol)
        sup = _cluster_level(lows, tol=level_tol)
        if res is None or sup is None or res <= sup:
            i += 1
            continue

        width = res - sup
        mid = (res + sup) / 2.0
        if mid <= 0:
            i += 1
            continue
        wpct = width / mid * 100
        if wpct > max_width_pct or wpct < min_width_pct:
            i += 1
            continue
        if max_width > 0 and width > max_width:
            i += 1
            continue

        res_sw = [s for s in recent if s.kind == "H" and _near(s.price, res, level_tol)]
        sup_sw = [s for s in recent if s.kind == "L" and _near(s.price, sup, level_tol)]
        if len(res_sw) < min_tests_each or len(sup_sw) < min_tests_each:
            i += 1
            continue

        rej_res = [s for s in res_sw if swing_has_rejection(candles, s, level=res, tol=level_tol)]
        rej_sup = [s for s in sup_sw if swing_has_rejection(candles, s, level=sup, tol=level_tol)]
        if require_reject:
            if len(rej_res) < min_reject_each or len(rej_sup) < min_reject_each:
                i += 1
                continue

        structure = sorted(res_sw + sup_sw, key=lambda s: s.i)
        if len(structure) < 3:
            i += 1
            continue
        if i - structure[-1].i > max_arm_lag + swing_right:
            i += 1
            continue

        start_i = structure[0].i
        er = _window_er(candles, start_i, i)
        if max_er > 0 and er > max_er:
            i += 1
            continue

        pad = width * break_buffer_pct
        if cpx > res + pad or cpx < sup - pad:
            i += 1
            continue

        life = predict_remaining_life(
            candles,
            start_i=start_i,
            i=i,
            res=res,
            sup=sup,
            n_rej_res=len(rej_res),
            n_rej_sup=len(rej_sup),
            n_tests_res=len(res_sw),
            n_tests_sup=len(sup_sw),
        )
        if min_pred_life > 0 and life < min_pred_life:
            i += 1
            continue
        if not arm_quality_ok(
            candles,
            start_i=start_i,
            i=i,
            res=res,
            sup=sup,
            min_edge_buf=min_edge_buf,
            max_atr_ratio=max_box_atr_ratio,
            max_recent_range_frac=max_recent_range_frac,
        ):
            i += 1
            continue

        if observe_bars <= 0:
            active = Box(
                start_i=start_i,
                end_i=i + 1,
                low=round(sup, 1),
                high=round(res, 1),
                detect_i=i,
                init_low=round(sup, 1),
                init_high=round(res, 1),
            )
        else:
            pending = {
                "ready_i": i,
                "start_i": start_i,
                "res": res,
                "sup": sup,
                "n_rej_res": len(rej_res),
                "n_rej_sup": len(rej_sup),
                "n_tests_res": len(res_sw),
                "n_tests_sup": len(sup_sw),
            }
        i += 1

    if active is not None and active.end_i - active.start_i >= min_box_bars:
        active.broken = False
        boxes.append(active)
    return prune_overlapping_boxes(boxes)


def box_quality_stats(candles: list[list[str]], boxes: list[Box]) -> dict[str, Any]:
    if not boxes:
        return {"n": 0}
    lags = []
    afters = []
    widths = []
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        lags.append(det - b.start_i)
        afters.append(max(0, b.end_i - det))
        widths.append(b.width)

    def med(xs: list[float]) -> float:
        s = sorted(xs)
        return s[len(s) // 2]

    return {
        "n": len(boxes),
        "med_lag": med(lags),
        "med_after": med(afters),
        "pct_after_le4": sum(1 for x in afters if x <= 4) / len(boxes),
        "pct_after_ge24": sum(1 for x in afters if x >= 24) / len(boxes),
        "med_width": med(widths),
        "n_alive": sum(1 for b in boxes if not b.broken),
    }
