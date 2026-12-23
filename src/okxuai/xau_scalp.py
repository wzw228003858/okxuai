"""XAU short-term directional scalp — pure signal / sizing (no I/O).

Rules:
1) Direction must be clear (EMA stack + slopes + min separation + price slope).
2) Fast in/out: TP must be fee-positive after round-trip; SL cuts faster than TP needs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class ScalpSignal:
    side: str  # buy | sell | flat
    reason: str
    last: float
    ema_fast: float
    ema_slow: float
    atr: float
    entry: float
    tp: float
    sl: float
    strength: float


def _ema(closes: list[float], n: int) -> list[float]:
    if not closes:
        return []
    n = max(1, int(n))
    k = 2.0 / (n + 1)
    out: list[float] = [0.0] * len(closes)
    if len(closes) < n:
        prev = closes[0]
        for i, c in enumerate(closes):
            prev = c if i == 0 else c * k + prev * (1 - k)
            out[i] = prev
        return out
    sma = sum(closes[:n]) / n
    out[n - 1] = sma
    for i in range(n, len(closes)):
        out[i] = closes[i] * k + out[i - 1] * (1 - k)
    for i in range(n - 1):
        out[i] = out[n - 1]
    return out


def _atr(candles: list[list[str]], n: int = 14) -> float:
    if len(candles) < 2:
        return 5.0
    n = min(n, len(candles) - 1)
    trs: list[float] = []
    for i in range(-n, 0):
        h = float(candles[i][2])
        l = float(candles[i][3])
        prev_c = float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    return sum(trs) / max(len(trs), 1)


def fee_floor_tp(
    last: float,
    *,
    fee_rate: float = 0.0005,
    slip_pad: float = 1.2,
) -> float:
    """Min points so round-trip fees + slip are covered (net > 0)."""
    return round(max(2.0 * last * float(fee_rate) + float(slip_pad), 2.5), 1)


def effective_tp(
    last: float,
    configured: float,
    *,
    fee_rate: float = 0.0005,
    slip_pad: float = 1.2,
    maker_fee: Optional[float] = None,
) -> float:
    # backward-compat: old callers passed maker_fee=
    rate = float(fee_rate if maker_fee is None else maker_fee)
    if maker_fee is not None and fee_rate == 0.0005:
        rate = float(maker_fee)
    return max(float(configured), fee_floor_tp(last, fee_rate=rate, slip_pad=slip_pad))


def round_tick(px: float, tick: float = 0.1) -> float:
    if tick <= 0:
        return round(px, 1)
    return round(round(px / tick) * tick, 1)


def detect_scalp(
    candles: list[list[str]],
    *,
    last: Optional[float] = None,
    ema_fast_n: int = 8,
    ema_slow_n: int = 21,
    pullback_atr_frac: float = 0.28,
    take_profit: float = 5.5,
    sl_atr_mult: float = 0.65,
    maker_fee: float = 0.0002,
    trade_fee: Optional[float] = None,
    tick: float = 0.1,
    pullback_only: bool = True,
    min_strength: float = 0.70,
    slope_lookback: int = 5,
    slip_pad: float = 1.2,
    # tighter entry timing (default on)
    strict_entry: bool = True,
    min_body_atr: float = 0.25,
    atr_tp_lo: float = 0.35,
    atr_tp_hi: float = 2.2,
) -> ScalpSignal:
    # need room for EMA55
    if len(candles) < max(ema_slow_n, 55) + 8:
        px = float(last or (candles[-1][4] if candles else 0))
        return ScalpSignal("flat", "not_enough_bars", px, 0, 0, 0, px, px, px, 0)

    closes = [float(c[4]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    opens = [float(c[1]) for c in candles]
    px = float(last if last is not None else closes[-1])
    ema_f = _ema(closes, ema_fast_n)
    ema_s = _ema(closes, ema_slow_n)
    atr = _atr(candles, 14)
    ef, es = ema_f[-1], ema_s[-1]
    lb = max(2, min(int(slope_lookback), len(ema_f) - 1))
    slope_f = ef - ema_f[-1 - lb]
    slope_s = es - ema_s[-1 - lb]
    strength = abs(ef - es) / max(atr, 1e-6)

    fee = float(trade_fee if trade_fee is not None else 0.0005)
    tp_pts = effective_tp(px, take_profit, fee_rate=fee, slip_pad=slip_pad)
    fee_lock = fee_floor_tp(px, fee_rate=fee, slip_pad=slip_pad)
    sl_pts = min(max(fee_lock * 0.85, atr * float(sl_atr_mult)), tp_pts * 0.70)
    sl_pts = max(sl_pts, 2.0)

    c0, c1, c2 = closes[-1], closes[-2], closes[-3]
    o0 = opens[-1]
    h0, l0 = highs[-1], lows[-1]
    h1, l1 = highs[-2], lows[-2]
    near = atr * pullback_atr_frac
    body = abs(c0 - o0)
    price_up = c0 > closes[-1 - lb]
    price_dn = c0 < closes[-1 - lb]

    # volatility must make TP reachable without being pure noise
    if atr < tp_pts * atr_tp_lo:
        return ScalpSignal(
            "flat", "atr_too_small", px, round(ef, 2), round(es, 2), round(atr, 2), px, px, px, round(strength, 3)
        )
    if atr > tp_pts * atr_tp_hi:
        return ScalpSignal(
            "flat", "atr_too_wild", px, round(ef, 2), round(es, 2), round(atr, 2), px, px, px, round(strength, 3)
        )

    bull_dir = (
        ef > es
        and slope_f > 0
        and slope_s >= 0
        and c0 > ef
        and price_up
        and strength >= min_strength
    )
    bear_dir = (
        ef < es
        and slope_f < 0
        and slope_s <= 0
        and c0 < ef
        and price_dn
        and strength >= min_strength
    )

    # pullback touch in last 5 bars
    touched_fast_lo = any(lows[-k] <= ef + near for k in range(2, 6))
    touched_fast_hi = any(highs[-k] >= ef - near for k in range(2, 6))

    # slower bias (timing filter): EMA21 vs EMA55
    ema55 = _ema(closes, 55)
    e55 = ema55[-1]
    bull_bias = ef > es > e55 and slope_f > 0
    bear_bias = ef < es < e55 and slope_f < 0

    # impulse = bar -2 broke prior 3-bar swing; confirm = bar -1 holds & continues
    swing_hi_pre = max(highs[-6:-2]) if len(highs) >= 6 else h1
    swing_lo_pre = min(lows[-6:-2]) if len(lows) >= 6 else l1
    impulse_long = c1 > swing_hi_pre and c1 > opens[-2] and (c1 - lows[-2]) >= (highs[-2] - c1)
    impulse_short = c1 < swing_lo_pre and c1 < opens[-2] and (highs[-2] - c1) >= (c1 - lows[-2])
    confirm_long = (
        impulse_long
        and touched_fast_lo
        and c0 > c1
        and c0 > o0
        and l0 >= lows[-2] - atr * 0.15
        and body >= atr * min_body_atr
    )
    confirm_short = (
        impulse_short
        and touched_fast_hi
        and c0 < c1
        and c0 < o0
        and h0 <= highs[-2] + atr * 0.15
        and body >= atr * min_body_atr
    )

    # path clear to TP: allow mild obstruction (0.7) for more fills
    obst_hi = max(highs[-16:-1]) if len(highs) >= 16 else h0
    obst_lo = min(lows[-16:-1]) if len(lows) >= 16 else l0
    room_long = not (0 < obst_hi - px < tp_pts * 0.70)
    room_short = not (0 < px - obst_lo < tp_pts * 0.70)

    side = "flat"
    reason = "no_setup"
    if not bull_dir and not bear_dir:
        if strength < min_strength:
            reason = "dir_unclear_weak_sep"
        elif (ef > es and slope_f <= 0) or (ef < es and slope_f >= 0):
            reason = "dir_unclear_slope"
        else:
            reason = "chop_no_trade"
    elif strict_entry:
        # primary: impulse + confirm (higher quality)
        # secondary: pullback break (more frequency)
        long_pb_break = (
            bull_dir
            and bull_bias
            and touched_fast_lo
            and c0 > h1
            and c0 > o0
            and body >= atr * min_body_atr * 0.85
            and (c0 - l0) >= (h0 - c0) * 0.9
            and room_long
        )
        short_pb_break = (
            bear_dir
            and bear_bias
            and touched_fast_hi
            and c0 < l1
            and c0 < o0
            and body >= atr * min_body_atr * 0.85
            and (h0 - c0) >= (c0 - l0) * 0.9
            and room_short
        )
        if bull_dir and bull_bias and confirm_long and room_long:
            side, reason = "buy", "long_impulse_confirm"
        elif bear_dir and bear_bias and confirm_short and room_short:
            side, reason = "sell", "short_impulse_confirm"
        elif long_pb_break:
            side, reason = "buy", "long_pb_break"
        elif short_pb_break:
            side, reason = "sell", "short_pb_break"
        elif bull_dir and not bull_bias:
            reason = "wait_slow_bias"
        elif bear_dir and not bear_bias:
            reason = "wait_slow_bias"
        elif bull_dir and (confirm_long or long_pb_break) and not room_long:
            reason = "blocked_swing_up"
        elif bear_dir and (confirm_short or short_pb_break) and not room_short:
            reason = "blocked_swing_down"
        elif bull_dir:
            reason = "trend_up_wait_confirm"
        elif bear_dir:
            reason = "trend_down_wait_confirm"
        else:
            reason = "struct_fail"
    else:
        long_pb = (l1 <= ef + near) and (c0 > c1) and (c0 >= h1)
        short_pb = (h1 >= ef - near) and (c0 < c1) and (c0 <= l1)
        long_mom = (c0 > c1 > c2) and (c0 - l0) > (h0 - c0) * 0.6
        short_mom = (c0 < c1 < c2) and (h0 - c0) > (c0 - l0) * 0.6
        if bull_dir and (long_pb or (long_mom and not pullback_only)):
            side = "buy"
            reason = "long_pullback" if long_pb else "long_momentum"
        elif bear_dir and (short_pb or (short_mom and not pullback_only)):
            side = "sell"
            reason = "short_pullback" if short_pb else "short_momentum"
        elif bull_dir:
            reason = "trend_up_wait_pullback"
        elif bear_dir:
            reason = "trend_down_wait_pullback"

    if side == "buy":
        entry = round_tick(px, tick)
        tp = round_tick(entry + tp_pts, tick)
        sl = round_tick(entry - sl_pts, tick)
    elif side == "sell":
        entry = round_tick(px, tick)
        tp = round_tick(entry - tp_pts, tick)
        sl = round_tick(entry + sl_pts, tick)
    else:
        entry = round_tick(px, tick)
        tp = entry
        sl = entry

    return ScalpSignal(
        side=side,
        reason=reason,
        last=px,
        ema_fast=round(ef, 2),
        ema_slow=round(es, 2),
        atr=round(atr, 2),
        entry=entry,
        tp=tp,
        sl=sl,
        strength=round(strength, 3),
    )


def size_contracts(
    *,
    equity: float,
    last: float,
    sl_pts: float,
    risk_frac: float,
    lever: float,
    ct_val: float,
    min_sz: float,
    margin_cap_frac: float,
) -> int:
    if last <= 0 or equity <= 0 or ct_val <= 0:
        return max(1, int(min_sz))
    risk_usdt = equity * risk_frac
    adverse = max(sl_pts, 2.0)
    raw = risk_usdt / (adverse * ct_val)
    mgn_cap = equity * margin_cap_frac
    if mgn_cap > 0 and lever > 0:
        max_by_mgn = (mgn_cap * lever) / (last * ct_val)
        raw = min(raw, max_by_mgn)
    return max(int(min_sz), int(raw))


def signal_to_dict(sig: ScalpSignal) -> dict[str, Any]:
    return {
        "side": sig.side,
        "reason": sig.reason,
        "last": sig.last,
        "ema_fast": sig.ema_fast,
        "ema_slow": sig.ema_slow,
        "atr": sig.atr,
        "entry": sig.entry,
        "tp": sig.tp,
        "sl": sig.sl,
        "strength": sig.strength,
    }
