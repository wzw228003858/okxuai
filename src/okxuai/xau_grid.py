"""XAU dense grid + light martingale — pure geometry / sizing (no I/O)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class GridBand:
    mid: float
    lo: float
    hi: float
    step: float
    levels_buy: list[float]
    levels_sell: list[float]
    atr: float
    paused_breakout: bool


def _round_tick(px: float, tick: float = 0.1) -> float:
    if tick <= 0:
        return round(px, 1)
    return round(round(px / tick) * tick, 1)


def atr_from_candles(candles: list[list[str]], n: int = 14) -> float:
    if len(candles) < 2:
        return 10.0
    n = min(n, len(candles) - 1)
    trs: list[float] = []
    for i in range(-n, 0):
        h = float(candles[i][2])
        l = float(candles[i][3])
        prev_c = float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    return sum(trs) / max(len(trs), 1)


def build_band(
    candles: list[list[str]],
    last: float,
    *,
    lookback: int = 48,
    band_atr_mult: float = 1.2,
    band_pct: float = 0.004,
    grid_num_side: int = 10,
    tick: float = 0.1,
    breakout_atr_mult: float = 1.8,
) -> GridBand:
    """Symmetric dense grid around rolling mid; pause if last far outside."""
    window = candles[-max(lookback, 8) :] if candles else []
    if not window:
        mid = last
        atr = max(last * band_pct, 5.0)
    else:
        mid = sum(float(c[4]) for c in window) / len(window)
        atr = atr_from_candles(candles, n=min(14, len(candles) - 1))
    half = max(atr * band_atr_mult, last * band_pct, grid_num_side * tick * 2)
    lo = _round_tick(mid - half, tick)
    hi = _round_tick(mid + half, tick)
    if hi <= lo:
        hi = _round_tick(lo + grid_num_side * tick, tick)
    step = max(tick, _round_tick((hi - lo) / max(grid_num_side * 2, 2), tick))
    # rebuild with clean step
    half_steps = grid_num_side
    mid_r = _round_tick(mid, tick)
    buys = [
        _round_tick(mid_r - step * i, tick) for i in range(1, half_steps + 1)
    ]
    sells = [
        _round_tick(mid_r + step * i, tick) for i in range(1, half_steps + 1)
    ]
    lo = buys[-1] if buys else lo
    hi = sells[-1] if sells else hi
    outside = abs(last - mid_r) > atr * breakout_atr_mult
    return GridBand(
        mid=mid_r,
        lo=lo,
        hi=hi,
        step=step,
        levels_buy=buys,
        levels_sell=sells,
        atr=atr,
        paused_breakout=outside,
    )


def fee_floor_tp(last: float, *, maker_fee: float = 0.0002, slip_pad: float = 0.8) -> float:
    """Min price move (points) so round-trip maker fees are covered."""
    # D > 2 * last * fee_rate  (see module notes)
    return round(max(2.0 * last * float(maker_fee) + slip_pad, 1.5), 1)


def effective_tp(last: float, configured: float, *, maker_fee: float = 0.0002) -> float:
    return max(float(configured), fee_floor_tp(last, maker_fee=maker_fee))


def base_contracts(
    *,
    equity: float,
    last: float,
    lever: float,
    risk_frac: float,
    tp_points: float,
    ct_val: float,
    min_sz: float,
    margin_cap: float,
    max_layers: int,
) -> int:
    """Size so worst-case max_layers * avg_mult ≈ risk_frac of equity at TP distance proxy."""
    if last <= 0 or ct_val <= 0 or equity <= 0:
        return max(1, int(min_sz))
    # Use TP distance as unit PnL; risk budget across layers with light martingale ~2x total sz
    risk_usdt = equity * risk_frac
    layer_budget = risk_usdt / max(max_layers * 1.2, 1.0)
    # loss if adverse move ≈ step*layers ≈ tp_points * 2 as rough
    adverse = max(tp_points * 2.0, 3.0)
    raw = layer_budget / (adverse * ct_val)
    # also cap by margin: margin_cap * lever / (last * ct_val) / (grid occupancy)
    if margin_cap > 0 and lever > 0:
        max_by_mgn = (margin_cap * lever) / (last * ct_val) / 8.0
        raw = min(raw, max_by_mgn)
    return max(int(min_sz), int(raw))


def martingale_sz(base: int, layer: int, mult: float, max_layers: int) -> int:
    layer = max(0, min(int(layer), max_layers - 1))
    sz = float(base)
    for _ in range(layer):
        sz *= mult
    return max(base, int(round(sz)))


def layer_from_position(
    pos_contracts: float,
    base: int,
    mult: float,
    max_layers: int,
) -> int:
    if base <= 0 or abs(pos_contracts) < base * 0.5:
        return 0
    cum = 0.0
    for layer in range(max_layers):
        cum += martingale_sz(base, layer, mult, max_layers)
        if abs(pos_contracts) <= cum + 0.5:
            return layer
    return max_layers - 1


def intent_book(
    band: GridBand,
    *,
    last: float,
    base_sz: int,
    tp: float,
    long_pos: float,
    short_pos: float,
    mart_mult: float,
    max_layers: int,
    allow_add: bool,
    prefix: str = "xg",
) -> list[dict[str, Any]]:
    """Resting grid intents + optional next martingale add on underwater side."""
    out: list[dict[str, Any]] = []
    if band.paused_breakout and not allow_add:
        return out
    # standard grid — skip marketable
    for px in band.levels_buy:
        if px >= last - 0.05:
            continue
        cid = f"{prefix}b{int(round(px * 10))}"[:32]
        out.append(
            {
                "side": "buy",
                "px": px,
                "tp": _round_tick(px + tp),
                "sz": base_sz,
                "clOrdId": cid,
                "role": "grid",
                "layer": 0,
            }
        )
    for px in band.levels_sell:
        if px <= last + 0.05:
            continue
        cid = f"{prefix}s{int(round(px * 10))}"[:32]
        out.append(
            {
                "side": "sell",
                "px": px,
                "tp": _round_tick(px - tp),
                "sz": base_sz,
                "clOrdId": cid,
                "role": "grid",
                "layer": 0,
            }
        )
    if not allow_add or band.paused_breakout:
        return out
    # light martingale: one extra resting order beyond current layer when in loss side
    if long_pos > 0:
        layer = layer_from_position(long_pos, base_sz, mart_mult, max_layers)
        if layer + 1 < max_layers:
            nxt = layer + 1
            px = _round_tick(last - band.step * (0.5 + nxt * 0.5))
            if px < last - 0.1:
                sz = martingale_sz(base_sz, nxt, mart_mult, max_layers)
                out.append(
                    {
                        "side": "buy",
                        "px": px,
                        "tp": _round_tick(px + tp),
                        "sz": sz,
                        "clOrdId": f"{prefix}mb{nxt}{int(round(px * 10))}"[:32],
                        "role": "martingale",
                        "layer": nxt,
                    }
                )
    if short_pos > 0:
        layer = layer_from_position(short_pos, base_sz, mart_mult, max_layers)
        if layer + 1 < max_layers:
            nxt = layer + 1
            px = _round_tick(last + band.step * (0.5 + nxt * 0.5))
            if px > last + 0.1:
                sz = martingale_sz(base_sz, nxt, mart_mult, max_layers)
                out.append(
                    {
                        "side": "sell",
                        "px": px,
                        "tp": _round_tick(px - tp),
                        "sz": sz,
                        "clOrdId": f"{prefix}ms{nxt}{int(round(px * 10))}"[:32],
                        "role": "martingale",
                        "layer": nxt,
                    }
                )
    return out
