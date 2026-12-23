"""Structure taxonomy: dense tiers + channels + transition.

Kinds are mutually exclusive for the active live book. Boundaries are
predicted early and updated in real time; a confirmed break ends the
structure and triggers rediscovery.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class StructureKind(str, Enum):
    DENSE_WIDE = "dense_wide"
    DENSE_MID = "dense_mid"
    DENSE_TIGHT = "dense_tight"
    CHANNEL_UP = "channel_up"
    CHANNEL_DOWN = "channel_down"
    TRANSITION = "transition"
    HALT = "halt"

    @property
    def is_dense(self) -> bool:
        return self in (
            StructureKind.DENSE_WIDE,
            StructureKind.DENSE_MID,
            StructureKind.DENSE_TIGHT,
        )

    @property
    def is_channel(self) -> bool:
        return self in (StructureKind.CHANNEL_UP, StructureKind.CHANNEL_DOWN)

    @property
    def is_tradable(self) -> bool:
        return self not in (StructureKind.TRANSITION, StructureKind.HALT)

    @property
    def label_zh(self) -> str:
        return {
            StructureKind.DENSE_WIDE: "窗体·宽",
            StructureKind.DENSE_MID: "窗体·中",
            StructureKind.DENSE_TIGHT: "窗体·紧",
            StructureKind.CHANNEL_UP: "通道↑",
            StructureKind.CHANNEL_DOWN: "通道↓",
            StructureKind.TRANSITION: "过渡",
            StructureKind.HALT: "暂停",
        }[self]

    @property
    def order_prefix(self) -> str:
        return {
            StructureKind.DENSE_WIDE: "xw",
            StructureKind.DENSE_MID: "xm",
            StructureKind.DENSE_TIGHT: "xt",
            StructureKind.CHANNEL_UP: "cu",
            StructureKind.CHANNEL_DOWN: "cd",
            StructureKind.TRANSITION: "tr",
            StructureKind.HALT: "hz",
        }[self]


# Width tiers in points (XAU 1H); tunable via recommend
TIGHT_MAX = 22.0
MID_MAX = 35.0
# Channel curvature split: |slope_low| (pts per 1H bar)
DEFAULT_CURVE_SPLIT = 0.35


def set_dense_thresholds(
    tight_max: Optional[float] = None,
    mid_max: Optional[float] = None,
) -> None:
    """Update global amplitude tier cutoffs (from recommend)."""
    global TIGHT_MAX, MID_MAX
    if tight_max is not None and float(tight_max) > 0:
        TIGHT_MAX = float(tight_max)
    if mid_max is not None and float(mid_max) > 0:
        MID_MAX = float(mid_max)
    if MID_MAX <= TIGHT_MAX:
        MID_MAX = TIGHT_MAX + 1.0


def classify_dense_tier(width: float) -> StructureKind:
    if width < TIGHT_MAX:
        return StructureKind.DENSE_TIGHT
    if width < MID_MAX:
        return StructureKind.DENSE_MID
    return StructureKind.DENSE_WIDE


def curve_band(state: "StructureState", *, split: float = DEFAULT_CURVE_SPLIT) -> str:
    """mild if |slope| < split else steep."""
    s = abs(float(getattr(state, "slope_low", 0.0) or 0.0))
    return "mild" if s < float(split) else "steep"


def stamp_subkind(state: "StructureState", *, curve_split: float = DEFAULT_CURVE_SPLIT) -> str:
    """
    Fine bucket under StructureKind (hot-switchable anytime):
      dense → tight|mid|wide (mirrors kind tier)
      channel → mild|steep (curvature)
    """
    if state.kind.is_dense:
        state.subkind = {
            StructureKind.DENSE_TIGHT: "tight",
            StructureKind.DENSE_MID: "mid",
            StructureKind.DENSE_WIDE: "wide",
        }.get(state.kind, "mid")
    elif state.kind.is_channel:
        state.subkind = curve_band(state, split=curve_split)
        state.curve = state.subkind
    else:
        state.subkind = ""
        state.curve = ""
    return state.subkind


def label_detail(state: "StructureState") -> str:
    """Chart / UI: always 窗体·* or 通道↑/↓·缓|陡 — never unlabeled."""
    base = state.kind.label_zh
    if state.kind.is_channel:
        tag = {"mild": "缓", "steep": "陡"}.get(state.subkind or state.curve or "", "")
        return f"{base}·{tag}" if tag else base
    if state.kind.is_dense:
        return base
    return base or "结构"


def resolve_channel_risk(
    kind: StructureKind,
    overrides: Optional[dict[str, Any]],
    state: "StructureState",
) -> tuple["StrategyRisk", str]:
    """
    Merge top-level channel risk with mild/steep sub-table by |slope_low|.
    Returns (effective_risk, band).
    """
    ov = dict(overrides or {})
    split = float(ov.pop("curve_split", DEFAULT_CURVE_SPLIT) or DEFAULT_CURVE_SPLIT)
    mild = ov.pop("mild", None)
    steep = ov.pop("steep", None)
    # drop non-risk nesting keys if any
    band = curve_band(state, split=split)
    sub = mild if band == "mild" else steep
    merged = dict(ov)
    if isinstance(sub, dict):
        for k, v in sub.items():
            if v is not None:
                merged[k] = v
    return risk_for(kind, merged), band


@dataclass
class StructureState:
    """Live predicted structure — single active book at a time."""

    kind: StructureKind = StructureKind.TRANSITION
    # predicted bounds at the current bar (channel: rails evaluated at i)
    pred_low: float = 0.0
    pred_high: float = 0.0
    pred_mid: float = 0.0
    # channel rails
    slope_low: float = 0.0
    slope_high: float = 0.0
    anchor_i: int = -1
    init_low: float = 0.0
    init_high: float = 0.0
    # span on 1H index
    start_i: int = -1
    detect_i: int = -1
    end_i: int = -1  # exclusive while open
    # break
    broken: bool = False
    break_side: str = ""  # up|down|""
    pending_break_side: str = ""  # awaiting close confirm
    pending_break_i: int = -1
    # meta
    bar: str = "1H"
    use_15m_assist: bool = True
    assist_confirmed: bool = True
    updated_at: float = 0.0
    note: str = ""
    structure_id: str = ""
    # subdivision: dense tight|mid|wide · channel mild|steep — may hot-switch anytime
    subkind: str = ""
    curve: str = ""  # alias of channel subkind for UI / ledger
    # gates / lifecycle
    await_retest: bool = False  # after break→new channel: wait for rail retest
    session: str = ""
    dxy_bias: str = "neutral"
    news_halt: bool = False

    def width(self) -> float:
        return max(0.0, self.pred_high - self.pred_low)

    def bounds_at(self, i: int) -> tuple[float, float]:
        if not self.kind.is_channel or self.anchor_i < 0:
            return self.pred_low, self.pred_high
        di = i - self.anchor_i
        lo = self.init_low + self.slope_low * di
        hi = self.init_high + self.slope_high * di
        if hi <= lo:
            return self.pred_low, self.pred_high
        return lo, hi

    def refresh_pred_at(self, i: int) -> None:
        lo, hi = self.bounds_at(i)
        self.pred_low = round(lo, 1)
        self.pred_high = round(hi, 1)
        self.pred_mid = round((lo + hi) / 2.0, 1)
        self.end_i = i + 1

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        d["label"] = label_detail(self)
        d["label_base"] = self.kind.label_zh
        d["subkind"] = self.subkind or ""
        d["curve"] = self.curve or (self.subkind if self.kind.is_channel else "")
        d["width"] = self.width()
        d["order_prefix"] = self.kind.order_prefix
        d["is_tradable"] = self.kind.is_tradable
        note = self.note or ""
        d["nested_inner"] = "nested" in note
        d["hot_switch"] = "hot_switch" in note
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "StructureState":
        kind_s = str(raw.get("kind") or "transition")
        try:
            kind = StructureKind(kind_s)
        except ValueError:
            kind = StructureKind.TRANSITION
        st = cls(kind=kind)
        for f in (
            "pred_low",
            "pred_high",
            "pred_mid",
            "slope_low",
            "slope_high",
            "init_low",
            "init_high",
        ):
            if f in raw and raw[f] is not None:
                setattr(st, f, float(raw[f]))
        for f in ("anchor_i", "start_i", "detect_i", "end_i", "pending_break_i"):
            if f in raw and raw[f] is not None:
                setattr(st, f, int(raw[f]))
        st.broken = bool(raw.get("broken", False))
        st.break_side = str(raw.get("break_side") or "")
        st.pending_break_side = str(raw.get("pending_break_side") or "")
        st.bar = str(raw.get("bar") or "1H")
        st.use_15m_assist = bool(raw.get("use_15m_assist", True))
        st.assist_confirmed = bool(raw.get("assist_confirmed", True))
        st.updated_at = float(raw.get("updated_at") or 0.0)
        st.note = str(raw.get("note") or "")
        st.structure_id = str(raw.get("structure_id") or "")
        st.subkind = str(raw.get("subkind") or "")
        st.curve = str(raw.get("curve") or "")
        st.await_retest = bool(raw.get("await_retest", False))
        st.session = str(raw.get("session") or "")
        st.dxy_bias = str(raw.get("dxy_bias") or "neutral")
        st.news_halt = bool(raw.get("news_halt", False))
        if not st.subkind:
            stamp_subkind(st)
        return st


@dataclass
class StrategyRisk:
    max_margin_usdt: float = 0.0  # 0 = no hard margin cap
    max_lots: int = 3
    lever: float = 20.0
    step: float = 1.0
    take_profit: float = 10.0
    edge_frac: float = 0.35
    break_buffer_pct: float = 0.02
    # channel: fraction of width for TP from entry rail; pyramid when max_lots>=2
    tp_frac: float = 0.65
    # soft_dense: False=skip trading (coverage only); True=half size
    trade_soft_dense: bool = False
    # channel curvature split threshold (|slope| pts/bar); used when nested mild/steep absent at call site
    curve_split: float = DEFAULT_CURVE_SPLIT

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_RISKS: dict[StructureKind, StrategyRisk] = {
    StructureKind.DENSE_WIDE: StrategyRisk(
        max_lots=1, step=3.0, take_profit=16.0, edge_frac=0.25, trade_soft_dense=False
    ),
    StructureKind.DENSE_MID: StrategyRisk(
        max_lots=1, step=1.0, take_profit=10.0, edge_frac=0.30, trade_soft_dense=False
    ),
    StructureKind.DENSE_TIGHT: StrategyRisk(
        max_lots=2, step=1.0, take_profit=5.0, edge_frac=0.20, trade_soft_dense=False
    ),
    StructureKind.CHANNEL_UP: StrategyRisk(
        max_lots=2, step=0.0, take_profit=14.0, edge_frac=0.25, tp_frac=0.70, trade_soft_dense=False
    ),
    StructureKind.CHANNEL_DOWN: StrategyRisk(
        max_lots=1, step=0.0, take_profit=10.0, edge_frac=0.22, tp_frac=0.55, trade_soft_dense=False
    ),
    StructureKind.TRANSITION: StrategyRisk(max_lots=0),
    StructureKind.HALT: StrategyRisk(max_lots=0),
}


def risk_for(kind: StructureKind, overrides: Optional[dict[str, Any]] = None) -> StrategyRisk:
    base = DEFAULT_RISKS.get(kind) or StrategyRisk()
    r = StrategyRisk(**asdict(base))
    if overrides:
        for k, v in overrides.items():
            # skip nested curve tables / unknown keys
            if k in ("mild", "steep") or isinstance(v, dict):
                continue
            if hasattr(r, k) and v is not None:
                setattr(r, k, type(getattr(r, k))(v))
    return r
