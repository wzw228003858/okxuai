from __future__ import annotations

from ..structure import StructureKind, StructureState
from .base import StrategyPlan, StructureStrategy

_ALL_PREFIXES = [
    StructureKind.DENSE_WIDE.order_prefix,
    StructureKind.DENSE_MID.order_prefix,
    StructureKind.DENSE_TIGHT.order_prefix,
    StructureKind.CHANNEL_UP.order_prefix,
    StructureKind.CHANNEL_DOWN.order_prefix,
]


class TransitionStrategy(StructureStrategy):
    kind = StructureKind.TRANSITION

    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        news = bool(state.news_halt) or str(state.note or "").startswith("news_halt")
        return StrategyPlan(
            kind=self.kind,
            action="flatten" if news else "idle",
            flatten=news,
            cancel_prefixes=list(_ALL_PREFIXES),
            summary="过渡·新闻全平" if news else "过渡·不新开",
            detail={"reason": state.note or "transition", "news_halt": news, "last": last},
        )
