"""Strategy interface and per-kind order builders."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from ..structure import StructureKind, StructureState, StrategyRisk, risk_for
from ..structure_gates import (
    apply_session_lots,
    channel_allowed_by_dxy,
    prefer_psych_orders,
    rank_orders_psych_first,
    snap_entry_to_psych,
)


@dataclass
class OrderIntent:
    side: str  # buy|sell
    px: float
    tp: float
    tag: str
    sz_lots: int = 1
    role: str = "entry"  # entry|pyramid|edge


def _apply_psych(orders: list[OrderIntent]) -> list[OrderIntent]:
    if not orders:
        return orders
    ranked = rank_orders_psych_first(orders)
    return prefer_psych_orders(ranked, keep_min=min(4, len(ranked)))


@dataclass
class StrategyPlan:
    kind: StructureKind
    action: str  # place|hold|flatten|idle
    orders: list[OrderIntent] = field(default_factory=list)
    flatten: bool = False
    cancel_prefixes: list[str] = field(default_factory=list)
    # After flatten, still sync/place new structure orders same tick (handover).
    continue_place: bool = False
    detail: dict[str, Any] = field(default_factory=dict)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "action": self.action,
            "flatten": self.flatten,
            "continue_place": self.continue_place,
            "cancel_prefixes": self.cancel_prefixes,
            "summary": self.summary,
            "orders": [
                {
                    "side": o.side,
                    "px": o.px,
                    "tp": o.tp,
                    "tag": o.tag,
                    "sz_lots": o.sz_lots,
                    "role": o.role,
                }
                for o in self.orders
            ],
            "detail": self.detail,
        }


class StructureStrategy(ABC):
    kind: StructureKind

    def __init__(self, risk: Optional[StrategyRisk] = None) -> None:
        self.risk = risk or risk_for(self.kind)

    @abstractmethod
    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        ...

    def _size_mult(self, state: StructureState) -> int:
        """soft_dense → half lots (at least 1 when trading)."""
        if "soft_dense" in (state.note or ""):
            return 1  # sz_lots stays 1 but max orders halved via risk
        return 1


def _soft_scale(state: StructureState, risk: StrategyRisk) -> int:
    """Effective max_lots. Disabled tiers stay 0. Soft/force OK when trade_soft_dense."""
    lots = max(int(risk.max_lots), 0)
    if lots <= 0:
        return 0
    note = state.note or ""
    softish = any(
        x in note
        for x in ("soft_dense", "force_dense", "force_channel", "tip_lock", "soft_channel")
    )
    if softish:
        if "soft_dense" in note or "force_dense" in note or "force_channel" in note:
            if not getattr(risk, "trade_soft_dense", False):
                return 0
            lots = max(1, lots // 2)
        elif lots >= 3:
            lots = max(2, lots - 1)
        return apply_session_lots(lots, state.session or "")
    return apply_session_lots(lots, state.session or "")


def _skip_soft(state: StructureState, risk: StrategyRisk) -> bool:
    """Skip provisional envelopes only when soft trading is off for that tier."""
    if int(risk.max_lots) <= 0:
        return True
    note = state.note or ""
    if any(x in note for x in ("soft_dense", "force_dense", "force_channel")):
        return not getattr(risk, "trade_soft_dense", False)
    return False


def _chasing_rail_fade(state: StructureState, *, up: bool) -> bool:
    """True when 'upper/lower rail' is just tracking a grind — fading it is toxic.

    Steep soft tip channels re-anchor with each new extreme, so price is always
    'at the rail' and dual-rail shorts/longs keep firing into the trend.
    """
    note = (state.note or "").lower()
    band = f"{getattr(state, 'curve', '') or ''} {getattr(state, 'subkind', '') or ''}".lower()
    if "steep" in band or "steep_grind" in note:
        return True
    if "soft_channel" in note or "tip_lock" in note:
        try:
            slope = abs(float(getattr(state, "slope_low", 0.0) or 0.0))
        except Exception:
            slope = 0.0
        if slope >= 1.2:
            return True
    if up and ("pierce_up" in note or "after_runaway" in note):
        return True
    if (not up) and ("pierce_down" in note or "after_runaway" in note):
        return True
    # last already outside / glued to far rail of a rising envelope
    try:
        lo = float(state.pred_low)
        hi = float(state.pred_high)
        last = float(getattr(state, "last", 0) or 0)
        width = max(hi - lo, 1e-6)
        # caller may not stamp last on state; ignore if missing
        if last > 0:
            if up and last >= hi - width * 0.08:
                # only treat as chase when slope is meaningful
                if abs(float(getattr(state, "slope_low", 0.0) or 0.0)) >= 0.8:
                    return True
            if (not up) and last <= lo + width * 0.08:
                if abs(float(getattr(state, "slope_low", 0.0) or 0.0)) >= 0.8:
                    return True
    except Exception:
        pass
    return False


def _arm_tip_lots(state: StructureState, risk: StrategyRisk) -> StrategyRisk:
    """Keep continuous book: if tip-locked on an armed tier, leave max_lots as configured."""
    return risk


def dense_ladder_orders(
    state: StructureState,
    risk: StrategyRisk,
    *,
    prefix: str,
) -> list[OrderIntent]:
    """Standard mid-style ladder: buy lower edge band / sell upper edge band."""
    lo, hi, mid = state.pred_low, state.pred_high, state.pred_mid
    width = hi - lo
    max_lots = _soft_scale(state, risk)
    if width <= 1e-9 or max_lots <= 0 or risk.step <= 0:
        return []
    edge = min(max(risk.edge_frac, 0.15), 0.5)
    buy_ceil = min(lo + width * edge, mid - 0.1)
    sell_floor = max(hi - width * edge, mid + 0.1)
    out: list[OrderIntent] = []
    lvl = round(lo / risk.step) * risk.step
    n = 0
    while lvl <= hi + 1e-9 and n < 80:
        if lo - 1e-9 <= lvl <= buy_ceil:
            out.append(
                OrderIntent(
                    side="buy",
                    px=round(lvl, 1),
                    tp=round(lvl + risk.take_profit, 1),
                    tag=f"{prefix}b{int(lvl * 10)}",
                    sz_lots=1,
                    role="entry",
                )
            )
        elif sell_floor - 1e-9 <= lvl <= hi + 1e-9:
            out.append(
                OrderIntent(
                    side="sell",
                    px=round(lvl, 1),
                    tp=round(lvl - risk.take_profit, 1),
                    tag=f"{prefix}s{int(lvl * 10)}",
                    sz_lots=1,
                    role="entry",
                )
            )
        lvl = round(lvl + risk.step, 1)
        n += 1
    max_orders = max(max_lots * 8, 6)
    if len(out) > max_orders:
        buys = [o for o in out if o.side == "buy"]
        sells = [o for o in out if o.side == "sell"]
        half = max_orders // 2
        out = buys[: half // 2] + buys[-half // 2 :] + sells[: half // 2] + sells[-half // 2 :]
    return _apply_psych(out)


def edge_only_ladder(
    state: StructureState,
    risk: StrategyRisk,
    *,
    prefix: str,
) -> list[OrderIntent]:
    """Wide boxes: only extreme edges — no mid-band clutter."""
    lo, hi, mid = state.pred_low, state.pred_high, state.pred_mid
    width = hi - lo
    max_lots = _soft_scale(state, risk)
    if width <= 1e-9 or max_lots <= 0 or risk.step <= 0:
        return []
    # tighter edge than mid (prefer 0.22–0.30)
    edge = min(max(risk.edge_frac, 0.18), 0.32)
    buy_ceil = lo + width * edge
    sell_floor = hi - width * edge
    # hard exclude center third
    center_lo = mid - width * 0.18
    center_hi = mid + width * 0.18
    out: list[OrderIntent] = []
    lvl = round(lo / risk.step) * risk.step
    n = 0
    while lvl <= hi + 1e-9 and n < 100:
        if center_lo < lvl < center_hi:
            lvl = round(lvl + risk.step, 1)
            n += 1
            continue
        if lo - 1e-9 <= lvl <= buy_ceil:
            out.append(
                OrderIntent(
                    side="buy",
                    px=round(lvl, 1),
                    tp=round(lvl + risk.take_profit, 1),
                    tag=f"{prefix}b{int(lvl * 10)}",
                    sz_lots=1,
                    role="edge",
                )
            )
        elif sell_floor - 1e-9 <= lvl <= hi + 1e-9:
            out.append(
                OrderIntent(
                    side="sell",
                    px=round(lvl, 1),
                    tp=round(lvl - risk.take_profit, 1),
                    tag=f"{prefix}s{int(lvl * 10)}",
                    sz_lots=1,
                    role="edge",
                )
            )
        lvl = round(lvl + risk.step, 1)
        n += 1
    max_orders = max(max_lots * 6, 4)
    if len(out) > max_orders:
        buys = [o for o in out if o.side == "buy"]
        sells = [o for o in out if o.side == "sell"]
        hb = max(1, max_orders // 2)
        out = buys[:hb] + sells[: max_orders - len(buys[:hb])]
    return _apply_psych(out)


def dual_edge_sparse(
    state: StructureState,
    risk: StrategyRisk,
    *,
    prefix: str,
    per_side: int = 2,
) -> list[OrderIntent]:
    """Tight boxes: only nearest levels to each rail — no mid ladder."""
    lo, hi = state.pred_low, state.pred_high
    width = hi - lo
    max_lots = _soft_scale(state, risk)
    if width <= 1e-9 or max_lots <= 0:
        return []
    step = max(risk.step, 0.5)
    n_side = min(per_side, max(1, max_lots))
    out: list[OrderIntent] = []
    for k in range(n_side):
        buy_px = round(lo + k * step, 1)
        if buy_px >= hi - 0.5:
            break
        out.append(
            OrderIntent(
                side="buy",
                px=buy_px,
                tp=round(buy_px + risk.take_profit, 1),
                tag=f"{prefix}b{int(buy_px * 10)}",
                sz_lots=1,
                role="edge",
            )
        )
    for k in range(n_side):
        sell_px = round(hi - k * step, 1)
        if sell_px <= lo + 0.5:
            break
        out.append(
            OrderIntent(
                side="sell",
                px=sell_px,
                tp=round(sell_px - risk.take_profit, 1),
                tag=f"{prefix}s{int(sell_px * 10)}",
                sz_lots=1,
                role="edge",
            )
        )
    return _apply_psych(out)


def rail_retest_orders(
    state: StructureState,
    risk: StrategyRisk,
    *,
    prefix: str,
    side: str,
    last: float,
    allow_pyramid: bool = True,
    tp_frac: float = 0.65,
    pyramid_frac: float = 0.35,
    both_rails: bool = False,
) -> list[OrderIntent]:
    """Channel: primary retest entry near rail + optional pyramid one lot deeper.

    both_rails=True → lower-rail long + upper-rail short (mean-reversion book).
    Entries stay resting (slightly off last) so attach SL is safe.
    """
    if both_rails or side == "both":
        # one lot per rail; avoid 4-leg pyramid clutter
        buys = rail_retest_orders(
            state,
            risk,
            prefix=prefix,
            side="buy",
            last=last,
            allow_pyramid=False,
            tp_frac=tp_frac,
            pyramid_frac=pyramid_frac,
            both_rails=False,
        )
        sells = rail_retest_orders(
            state,
            risk,
            prefix=prefix,
            side="sell",
            last=last,
            allow_pyramid=False,
            tp_frac=tp_frac,
            pyramid_frac=pyramid_frac,
            both_rails=False,
        )
        return buys + sells

    lo, hi = state.pred_low, state.pred_high
    width = max(hi - lo, 1e-6)
    edge = min(max(risk.edge_frac, 0.15), 0.40)
    max_lots = _soft_scale(state, risk)
    if max_lots <= 0:
        return []
    out: list[OrderIntent] = []

    if side == "buy":
        zone_hi = lo + width * edge
        entry = round((lo + zone_hi) / 2.0, 1)
        # prefer near last but keep resting (buy below last)
        if lo <= last <= zone_hi:
            entry = round(min(last - 0.2, entry), 1)
            entry = max(entry, lo)
        entry = snap_entry_to_psych(entry, lo, zone_hi)
        tp = round(min(hi - 1.0, lo + width * tp_frac), 1)
        if tp <= entry:
            tp = round(entry + max(risk.take_profit, width * 0.35), 1)
        out.append(
            OrderIntent(
                side="buy",
                px=entry,
                tp=tp,
                tag=f"{prefix}b",
                sz_lots=1,
                role="entry",
            )
        )
        if allow_pyramid and max_lots >= 2:
            pyr = round(lo + width * min(pyramid_frac, edge * 0.7), 1)
            pyr = snap_entry_to_psych(pyr, lo, zone_hi)
            if pyr < entry - 0.5:
                out.append(
                    OrderIntent(
                        side="buy",
                        px=pyr,
                        tp=tp,
                        tag=f"{prefix}b2",
                        sz_lots=1,
                        role="pyramid",
                    )
                )
    else:
        zone_lo = hi - width * edge
        entry = round((hi + zone_lo) / 2.0, 1)
        # prefer near last but keep resting (sell above last) — so tip@上沿 still posts short
        if zone_lo <= last <= hi:
            entry = round(max(last + 0.2, entry), 1)
            entry = min(entry, hi)
        entry = snap_entry_to_psych(entry, zone_lo, hi)
        # if psych snap fell marketable, nudge above last
        if entry <= last + 0.05:
            entry = round(min(hi, last + 0.2), 1)
        tp = round(max(lo + 1.0, hi - width * tp_frac), 1)
        if tp >= entry:
            tp = round(entry - max(risk.take_profit, width * 0.35), 1)
        out.append(
            OrderIntent(
                side="sell",
                px=entry,
                tp=tp,
                tag=f"{prefix}s",
                sz_lots=1,
                role="entry",
            )
        )
        if allow_pyramid and max_lots >= 2:
            pyr = round(hi - width * min(pyramid_frac, edge * 0.7), 1)
            pyr = snap_entry_to_psych(pyr, zone_lo, hi)
            if pyr > entry + 0.5:
                out.append(
                    OrderIntent(
                        side="sell",
                        px=pyr,
                        tp=tp,
                        tag=f"{prefix}s2",
                        sz_lots=1,
                        role="pyramid",
                    )
                )
    return out
