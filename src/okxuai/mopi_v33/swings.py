"""Swing anchors and bias for mopi v3.3."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from okxuai.box_v2 import Swing, find_swings

from .params import MopiParams

Bias = Literal["short", "long", "flat"]


@dataclass(frozen=True)
class SwingAnchor:
    near_resist: Optional[float]
    near_support: Optional[float]
    far_resist: Optional[float]
    far_support: Optional[float]
    bias: Bias


def swings_in_lookback(
    candles: list[list[str]],
    *,
    end_i: int,
    lb: int,
    lookback: int,
) -> list[Swing]:
    """Confirmed swings with center in [end_i-lookback, end_i-lb)."""
    end_i = min(end_i, len(candles))
    if end_i <= lb * 2:
        return []
    all_sw = find_swings(candles, left=lb, right=lb, end_i=end_i)
    lo = max(0, end_i - lookback)
    # center must have right confirmation: i + lb < end_i  (already enforced by find_swings)
    return [s for s in all_sw if s.i >= lo]


def nearest_resist(
    swings: list[Swing],
    px: float,
    *,
    min_mult: float,
) -> Optional[float]:
    floor = px * min_mult
    cands = [s.price for s in swings if s.kind == "H" and s.price > floor]
    if not cands:
        return None
    return min(cands, key=lambda p: p - px)


def nearest_support(
    swings: list[Swing],
    px: float,
    *,
    max_mult: float,
) -> Optional[float]:
    ceil = px * max_mult
    cands = [s.price for s in swings if s.kind == "L" and s.price < ceil]
    if not cands:
        return None
    return min(cands, key=lambda p: px - p)


def second_far_level(
    swings: list[Swing],
    *,
    kind: Literal["H", "L"],
    near: float,
    atr: float,
    min_sep_atr: float,
    fallback_atr: float,
    side_sign: int,
) -> float:
    """Far = first swing beyond near with |p-near| > min_sep_atr*ATR; else ±fallback*ATR.

    Aligns with reference: next(r for r in res[1:] if r > r1 + 0.6*atr)
    i.e. walk outward from near, take the first swing past the 0.6×ATR band.
    """
    sep = abs(float(atr) * float(min_sep_atr))
    if kind == "H":
        cands = sorted(
            [s.price for s in swings if s.kind == "H" and s.price > near + sep]
        )
        if cands:
            return float(cands[0])
        return float(near + fallback_atr * atr)
    cands = sorted(
        [s.price for s in swings if s.kind == "L" and s.price < near - sep],
        reverse=True,
    )
    if cands:
        return float(cands[0])
    return float(near - fallback_atr * atr)


def bias_from_swings(swings: list[Swing], px: float) -> Bias:
    highs = [s.price for s in swings if s.kind == "H"]
    lows = [s.price for s in swings if s.kind == "L"]
    if not highs or not lows:
        return "flat"
    up = min(abs(h - px) for h in highs)
    dn = min(abs(px - l) for l in lows)
    if up < dn:
        return "short"
    if dn < up:
        return "long"
    return "flat"


def build_4h_anchor(
    candles_4h: list[list[str]],
    *,
    end_i: int,
    px: float,
    atr: float,
    params: MopiParams,
) -> SwingAnchor:
    lb = int(params.swing_4h.get("lb") or 2)
    lookback = int(params.swing_4h.get("lookback") or 30)
    sw = swings_in_lookback(candles_4h, end_i=end_i, lb=lb, lookback=lookback)
    r1 = nearest_resist(sw, px, min_mult=params.near_resist_mult)
    s1 = nearest_support(sw, px, max_mult=params.near_support_mult)
    far_r = None
    far_s = None
    if r1 is not None and atr > 0:
        far_r = second_far_level(
            sw,
            kind="H",
            near=r1,
            atr=atr,
            min_sep_atr=params.far_min_atr_sep,
            fallback_atr=params.far_fallback_atr,
            side_sign=1,
        )
    if s1 is not None and atr > 0:
        far_s = second_far_level(
            sw,
            kind="L",
            near=s1,
            atr=atr,
            min_sep_atr=params.far_min_atr_sep,
            fallback_atr=params.far_fallback_atr,
            side_sign=-1,
        )
    return SwingAnchor(
        near_resist=r1,
        near_support=s1,
        far_resist=far_r,
        far_support=far_s,
        bias=bias_from_swings(sw, px),
    )


def bias_1h(
    candles_1h: list[list[str]],
    *,
    end_i: int,
    px: float,
    params: MopiParams,
) -> Bias:
    lb = int(params.swing_1h.get("lb") or 2)
    lookback = int(params.swing_1h.get("lookback") or 48)
    sw = swings_in_lookback(candles_1h, end_i=end_i, lb=lb, lookback=lookback)
    return bias_from_swings(sw, px)


def resonance_mult(bias_4h: Bias, bias_1h_val: Bias, params: MopiParams) -> float:
    if bias_4h in ("short", "long") and bias_4h == bias_1h_val:
        return float(params.f29a_resonance_mult)
    return 1.0
