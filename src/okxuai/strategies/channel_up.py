from __future__ import annotations

from typing import Any, Optional

from ..structure import StructureKind, StructureState, resolve_channel_risk, risk_for
from ..structure_gates import channel_allowed_by_dxy
from .base import (
    StrategyPlan,
    StructureStrategy,
    _arm_tip_lots,
    _chasing_rail_fade,
    _skip_soft,
    rail_retest_orders,
)


class ChannelUpStrategy(StructureStrategy):
    kind = StructureKind.CHANNEL_UP

    def __init__(
        self,
        risk=None,
        overrides: Optional[dict[str, Any]] = None,
    ) -> None:
        self._overrides = dict(overrides or {})
        super().__init__(risk or risk_for(self.kind, self._overrides))

    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        risk, band = resolve_channel_risk(self.kind, self._overrides, state)
        self.risk = risk  # keep soft-scale / helpers consistent
        risk = _arm_tip_lots(state, risk)
        self.risk = risk
        if state.broken:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                cancel_prefixes=[self.kind.order_prefix],
                summary="通道↑破轨全平",
                detail={"reason": f"break_{state.break_side}", "curve": band},
            )
        if int(risk.max_lots) <= 0:
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary=f"通道↑·{band}停用",
                detail={"disabled": True, "curve": band},
            )
        if state.news_halt:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="通道↑·新闻全平",
                detail={"news_halt": True, "curve": band},
            )
        if not channel_allowed_by_dxy(self.kind.value, state.dxy_bias or "neutral"):
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="通道↑·DXY逆风不开",
                detail={"dxy_bias": state.dxy_bias, "curve": band},
            )
        if state.await_retest:
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="通道↑·等回踩",
                detail={"await_retest": True, "last": last, "curve": band},
            )
        tp_frac = float(getattr(risk, "tp_frac", 0.65) or 0.65)
        if _skip_soft(state, risk):
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="通道↑·软定界不交易",
                detail={"soft_skip": True, "curve": band},
            )
        # Steep/soft tip rails chase price upward → "上沿空" always looks valid
        # and keeps shorting the grind. Only fade upper rail on stable bands.
        chase = _chasing_rail_fade(state, up=True)
        if chase:
            orders = rail_retest_orders(
                state,
                risk,
                prefix=self.kind.order_prefix,
                side="buy",
                last=last,
                allow_pyramid=False,
                tp_frac=tp_frac,
                both_rails=False,
            )
            book = "追轨·只下多"
            both = False
        else:
            orders = rail_retest_orders(
                state,
                risk,
                prefix=self.kind.order_prefix,
                side="both",
                last=last,
                allow_pyramid=False,
                tp_frac=tp_frac,
                both_rails=True,
            )
            book = "双轨下多上空"
            both = True
        lo, hi = state.pred_low, state.pred_high
        n_buy = sum(1 for o in orders if o.side == "buy")
        n_sell = sum(1 for o in orders if o.side == "sell")
        return StrategyPlan(
            kind=self.kind,
            action="place" if orders else "idle",
            orders=orders,
            cancel_prefixes=[self.kind.order_prefix],
            summary=f"通道↑{band}{book}" + (f" b{n_buy}/s{n_sell}" if orders else ""),
            detail={
                "entry_zone_buy": [round(lo, 1), round(lo + (hi - lo) * risk.edge_frac, 1)],
                "entry_zone_sell": [round(hi - (hi - lo) * risk.edge_frac, 1), round(hi, 1)],
                "tp_frac": tp_frac,
                "take_profit": risk.take_profit,
                "edge_frac": risk.edge_frac,
                "max_lots": risk.max_lots,
                "sl_break_long": round(lo, 1),
                "sl_break_short": round(hi, 1),
                "both_rails": both,
                "chase_rail_fade": chase,
                "dxy_bias": state.dxy_bias,
                "session": state.session,
                "curve": band,
                "slope": round(abs(float(state.slope_low or 0.0)), 4),
                "last": last,
            },
        )
