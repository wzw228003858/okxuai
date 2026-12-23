"""4H ATR% grading for mopi v3.3."""
from __future__ import annotations

from typing import Literal

from .params import MopiParams

VolGrade = Literal["low", "mid", "high"]


def atr_wilder(candles: list[list[str]], end_i: int, period: int) -> float:
    """ATR ending at candles[end_i-1] (exclusive end_i). Needs end_i >= period+1."""
    if end_i < period + 1 or period < 1:
        return 0.0
    trs: list[float] = []
    for i in range(1, end_i):
        h = float(candles[i][2])
        l = float(candles[i][3])
        prev_c = float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    if len(trs) < period:
        return 0.0
    # Wilder seed = SMA of first `period` TRs, then Wilder smooth
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return float(atr)


def atr_pct(candles: list[list[str]], end_i: int, period: int) -> tuple[float, float]:
    """Return (atr_abs, atr_pct) using close of candles[end_i-1]."""
    atr = atr_wilder(candles, end_i, period)
    if atr <= 0 or end_i < 1:
        return 0.0, 0.0
    close = float(candles[end_i - 1][4])
    if close <= 0:
        return atr, 0.0
    return atr, atr / close * 100.0


def grade_atr_pct(inst_id: str, atr_pct_val: float, params: MopiParams) -> VolGrade:
    th = params.atr_thresholds_pct.get(inst_id) or {"p33": 1.0, "p66": 1.5}
    p33 = float(th["p33"])
    p66 = float(th["p66"])
    if atr_pct_val < p33:
        return "low"
    if atr_pct_val < p66:
        return "mid"
    return "high"


def f2a_for_grade(grade: VolGrade, params: MopiParams) -> float:
    return float(params.f2a_mult.get(grade) or 1.0)
