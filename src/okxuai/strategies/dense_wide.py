from __future__ import annotations

from ..structure import StructureKind, StructureState
from .base import StrategyPlan, StructureStrategy, _arm_tip_lots, _skip_soft, edge_only_ladder


class DenseWideStrategy(StructureStrategy):
    kind = StructureKind.DENSE_WIDE

    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        self.risk = _arm_tip_lots(state, self.risk)
        if state.broken:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                cancel_prefixes=[self.kind.order_prefix],
                summary="宽幅破沿全平",
                detail={"reason": "broken"},
            )
        if int(self.risk.max_lots) <= 0:
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="宽幅·本档停用",
                detail={"disabled": True},
            )
        if state.news_halt:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="宽幅·新闻全平",
                detail={"news_halt": True},
            )
        if _skip_soft(state, self.risk):
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="宽幅·软定界不交易",
                detail={"soft_skip": True, "last": last},
            )
        orders = edge_only_ladder(state, self.risk, prefix=self.kind.order_prefix)
        soft = "soft_dense" in (state.note or "")
        return StrategyPlan(
            kind=self.kind,
            action="place" if orders else "idle",
            orders=orders,
            cancel_prefixes=[self.kind.order_prefix],
            summary="宽幅边缘密单" + ("·软定界半仓" if soft else ""),
            detail={
                "tier": "wide",
                "mode": "edge_only",
                "n": len(orders),
                "last": last,
                "soft": soft,
            },
        )
