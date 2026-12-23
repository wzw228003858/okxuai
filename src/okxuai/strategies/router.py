"""Route StructureState → per-kind strategy plan."""
from __future__ import annotations

from typing import Any, Optional

from ..structure import StructureKind, StructureState, risk_for
from .base import StrategyPlan, StructureStrategy
from .channel_down import ChannelDownStrategy
from .channel_up import ChannelUpStrategy
from .dense_mid import DenseMidStrategy
from .dense_tight import DenseTightStrategy
from .dense_wide import DenseWideStrategy
from .transition import TransitionStrategy


def build_strategies(risk_overrides: Optional[dict[str, dict[str, Any]]] = None) -> dict[StructureKind, StructureStrategy]:
    ov = risk_overrides or {}
    return {
        StructureKind.DENSE_WIDE: DenseWideStrategy(risk_for(StructureKind.DENSE_WIDE, ov.get("dense_wide"))),
        StructureKind.DENSE_MID: DenseMidStrategy(risk_for(StructureKind.DENSE_MID, ov.get("dense_mid"))),
        StructureKind.DENSE_TIGHT: DenseTightStrategy(risk_for(StructureKind.DENSE_TIGHT, ov.get("dense_tight"))),
        StructureKind.CHANNEL_UP: ChannelUpStrategy(overrides=ov.get("channel_up")),
        StructureKind.CHANNEL_DOWN: ChannelDownStrategy(overrides=ov.get("channel_down")),
        StructureKind.TRANSITION: TransitionStrategy(risk_for(StructureKind.TRANSITION)),
        StructureKind.HALT: TransitionStrategy(risk_for(StructureKind.HALT)),
    }


class StrategyRouter:
    def __init__(self, risk_overrides: Optional[dict[str, dict[str, Any]]] = None) -> None:
        self.strategies = build_strategies(risk_overrides)
        self._prev_kind: Optional[StructureKind] = None

    def plan(self, state: StructureState, *, last: float) -> StrategyPlan:
        kind = state.kind
        if kind == StructureKind.HALT:
            kind = StructureKind.TRANSITION
        strat = self.strategies.get(kind) or self.strategies[StructureKind.TRANSITION]
        plan = strat.plan(state, last=last)
        # cancel previous strategy prefixes on kind switch; flatten only for transition.
        # Fine-grained flatten/continue_place is applied by structure_handover in live/backtest.
        if self._prev_kind is not None and self._prev_kind != state.kind:
            prev = self.strategies.get(self._prev_kind)
            if prev and prev.kind.order_prefix not in plan.cancel_prefixes:
                plan.cancel_prefixes = list(plan.cancel_prefixes) + [prev.kind.order_prefix]
            if state.kind == StructureKind.TRANSITION:
                plan.flatten = True
                plan.continue_place = False
                plan.action = "flatten"
        self._prev_kind = state.kind
        return plan
