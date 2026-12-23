from __future__ import annotations

from ..structure import StructureKind, StructureState
from .base import StrategyPlan, StructureStrategy, _skip_soft, dual_edge_sparse


class DenseTightStrategy(StructureStrategy):
    kind = StructureKind.DENSE_TIGHT

    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        if state.broken:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                cancel_prefixes=[self.kind.order_prefix],
                summary="窄幅破沿全平",
                detail={"reason": "broken"},
            )
        if int(self.risk.max_lots) <= 0:
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="窄幅·本档停用",
                detail={"disabled": True},
            )
        if state.news_halt:
            return StrategyPlan(
                kind=self.kind,
                action="flatten",
                flatten=True,
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="窄幅·新闻全平",
                detail={"news_halt": True},
            )
        if _skip_soft(state, self.risk):
            return StrategyPlan(
                kind=self.kind,
                action="idle",
                orders=[],
                cancel_prefixes=[self.kind.order_prefix],
                summary="窄幅·软定界不交易",
                detail={"soft_skip": True, "last": last},
            )
        orders = dual_edge_sparse(
            state,
            self.risk,
            prefix=self.kind.order_prefix,
            per_side=2,
        )
        soft = "soft_dense" in (state.note or "")
        return StrategyPlan(
            kind=self.kind,
            action="place" if orders else "idle",
            orders=orders,
            cancel_prefixes=[self.kind.order_prefix],
            summary="窄幅双沿少档" + ("·软定界半仓" if soft else ""),
            detail={
                "tier": "tight",
                "mode": "dual_edge_sparse",
                "n": len(orders),
                "last": last,
                "soft": soft,
            },
        )
