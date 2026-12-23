"""F9b ladder construction + trend filter."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from .atr import VolGrade, f2a_for_grade
from .params import MopiParams
from .swings import Bias, SwingAnchor, resonance_mult

Side = Literal["short", "long"]
LevelKind = Literal["near", "mid", "far"]


@dataclass(frozen=True)
class LadderOrder:
    inst_id: str
    side: Side
    level_kind: LevelKind
    level_idx: int
    entry: float
    sl: float
    tp1: float
    tp2: float
    notional: float
    atr: float
    grade: VolGrade
    f2a: float
    f29a: float


def trend_allowed_sides(ret_24h: float, params: MopiParams) -> set[Side]:
    """Trend gate on |24h| move.

    - counter (default/v3.3): up → only short; down → only long (fade)
    - follow: up → only long; down → only short (with-trend)
    """
    thr = float(params.trend_filter_abs_pct)
    mode = str(getattr(params, "trend_filter_mode", "counter") or "counter").lower()
    if ret_24h > thr:
        return {"long"} if mode == "follow" else {"short"}
    if ret_24h < -thr:
        return {"short"} if mode == "follow" else {"long"}
    return {"short", "long"}


def _sl_mult(inst_id: str, kind: LevelKind, params: MopiParams) -> float:
    row = params.sl_atr_mult.get(inst_id) or {"near_mid": 1.5, "far": 1.2}
    if kind == "far":
        return float(row.get("far") or 1.2)
    return float(row.get("near_mid") or 1.5)


def _tp_prices(entry: float, sl: float, side: Side, params: MopiParams) -> tuple[float, float]:
    r = abs(entry - sl)
    t1m = float(params.tp_r_mult.get("t1") or 1.5)
    t2m = float(params.tp_r_mult.get("t2") or 2.5)
    if side == "long":
        return entry + t1m * r, entry + t2m * r
    return entry - t1m * r, entry - t2m * r


def _sl_price(entry: float, atr: float, side: Side, kind: LevelKind, inst_id: str, params: MopiParams) -> float:
    m = _sl_mult(inst_id, kind, params)
    if side == "long":
        return entry - m * atr
    return entry + m * atr


def build_ladders(
    *,
    inst_id: str,
    px: float,
    atr: float,
    grade: VolGrade,
    anchor: SwingAnchor,
    bias_1h: Bias,
    equity: float,
    ret_24h: float,
    params: MopiParams,
) -> list[LadderOrder]:
    if atr <= 0 or px <= 0 or equity <= 0:
        return []
    allowed = trend_allowed_sides(ret_24h, params)
    f2a = f2a_for_grade(grade, params)
    f29a = resonance_mult(anchor.bias, bias_1h, params)
    notional = params.notional_per_level(equity, f2a=f2a, f29a=f29a)
    if notional <= 0:
        return []

    offsets = list(params.ladder_offsets_atr.get(grade) or [0.0])
    include_far = bool(params.ladder_include_far.get(grade))
    out: list[LadderOrder] = []

    def add(side: Side, entry: float, kind: LevelKind, idx: int) -> None:
        if side not in allowed:
            return
        if entry <= 0:
            return
        # Shorts must be above px; longs below (limit resting away from market)
        if side == "short" and entry <= px:
            return
        if side == "long" and entry >= px:
            return
        sl = _sl_price(entry, atr, side, kind, inst_id, params)
        tp1, tp2 = _tp_prices(entry, sl, side, params)
        out.append(
            LadderOrder(
                inst_id=inst_id,
                side=side,
                level_kind=kind,
                level_idx=idx,
                entry=float(entry),
                sl=float(sl),
                tp1=float(tp1),
                tp2=float(tp2),
                notional=float(notional),
                atr=float(atr),
                grade=grade,
                f2a=float(f2a),
                f29a=float(f29a),
            )
        )

    # shorts from resist
    if anchor.near_resist is not None:
        r1 = float(anchor.near_resist)
        for i, off in enumerate(offsets):
            kind: LevelKind = "near" if i == 0 else "mid"
            add("short", r1 + float(off) * atr, kind, i)
        if include_far and anchor.far_resist is not None:
            add("short", float(anchor.far_resist), "far", len(offsets))

    # longs from support
    if anchor.near_support is not None:
        s1 = float(anchor.near_support)
        for i, off in enumerate(offsets):
            kind = "near" if i == 0 else "mid"
            add("long", s1 - float(off) * atr, kind, i)
        if include_far and anchor.far_support is not None:
            add("long", float(anchor.far_support), "far", len(offsets))

    return out
