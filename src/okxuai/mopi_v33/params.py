"""Machine-readable mopi v3.3 parameters."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from okxuai.paths import app_root

INSTS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")


@dataclass(frozen=True)
class MopiParams:
    version: str = "v3.3"
    universe: tuple[str, ...] = INSTS
    lever: float = 10.0
    margin_frac_per_level: float = 0.10
    seed_equity: float = 500.0
    fee_maker: float = 0.0002
    fee_taker: float = 0.0005
    place_hhmm_bj: tuple[int, int] = (8, 20)
    funding_hhmm_bj: tuple[int, int] = (8, 0)
    max_hold_ms: int = 86_400_000
    atr_period: int = 14
    atr_bar: str = "4H"
    atr_thresholds_pct: dict[str, dict[str, float]] = field(default_factory=dict)
    f2a_mult: dict[str, float] = field(
        default_factory=lambda: {"low": 1.5, "mid": 1.0, "high": 0.5}
    )
    f29a_resonance_mult: float = 1.2
    swing_4h: dict[str, int] = field(
        default_factory=lambda: {"lb": 2, "lookback": 30}
    )
    swing_1h: dict[str, int] = field(
        default_factory=lambda: {"lb": 2, "lookback": 48}
    )
    near_resist_mult: float = 1.002
    near_support_mult: float = 0.998
    far_min_atr_sep: float = 0.6
    far_fallback_atr: float = 1.5
    ladder_offsets_atr: dict[str, list[float]] = field(default_factory=dict)
    ladder_include_far: dict[str, bool] = field(default_factory=dict)
    sl_atr_mult: dict[str, dict[str, float]] = field(default_factory=dict)
    tp_r_mult: dict[str, float] = field(
        default_factory=lambda: {"t1": 1.5, "t2": 2.5}
    )
    tp_t1_frac: float = 0.5
    # True: skip T1 half-close; full size rides to T2 (option 3).
    tp_skip_t1: bool = False
    # >0: after favorable move of be_at_r * R, move SL to entry (option 2).
    be_at_r: float = 0.0
    trend_filter_abs_pct: float = 0.05
    # counter = fade big 24h move (v3.3 default); follow = with-trend.
    trend_filter_mode: str = "counter"
    bj_tz_offset_hours: int = 8
    exit_slip: float = 0.0  # reference BT: taker only; no extra exit slip
    # Live-ish sizing: use totalEq (realized + mark uPnL) and lock margin.
    size_from_mtm: bool = True
    margin_lock: bool = True
    # Reject / shrink open if available margin below this fraction of target.
    min_margin_fill_frac: float = 0.05

    def margin_for_notional(self, notional: float) -> float:
        lev = max(1e-9, float(self.lever))
        return abs(float(notional)) / lev

    def notional_per_level(self, equity: float, *, f2a: float, f29a: float) -> float:
        """Margin = equity * 10% * f2a * f29a; notional = margin * lever."""
        m = float(equity) * float(self.margin_frac_per_level) * float(f2a) * float(f29a)
        return m * float(self.lever)

    def target_margin(self, equity: float, *, f2a: float, f29a: float) -> float:
        return float(equity) * float(self.margin_frac_per_level) * float(f2a) * float(f29a)


def _defaults() -> dict[str, Any]:
    return {
        "atr_thresholds_pct": {
            "BTC-USDT-SWAP": {"p33": 1.04, "p66": 1.44},
            "ETH-USDT-SWAP": {"p33": 1.41, "p66": 1.93},
            "SOL-USDT-SWAP": {"p33": 1.53, "p66": 2.14},
        },
        "ladder_offsets_atr": {
            "low": [0.0, 0.2, 0.4, 0.6, 0.8],
            "mid": [0.0, 0.3, 0.6],
            "high": [0.0],
        },
        "ladder_include_far": {"low": True, "mid": False, "high": False},
        "sl_atr_mult": {
            "BTC-USDT-SWAP": {"near_mid": 1.5, "far": 1.2},
            "ETH-USDT-SWAP": {"near_mid": 1.5, "far": 1.2},
            "SOL-USDT-SWAP": {"near_mid": 1.2, "far": 1.2},
        },
    }


def load_params(path: str | Path | None = None) -> MopiParams:
    p = Path(path) if path else app_root() / "runs" / "mopi_v33_params.json"
    raw: dict[str, Any] = {}
    if p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
    d = _defaults()
    for k, v in d.items():
        raw.setdefault(k, v)
    hh = raw.get("place_hhmm_bj") or [8, 20]
    fh = raw.get("funding_hhmm_bj") or [8, 0]
    return MopiParams(
        version=str(raw.get("version") or "v3.3"),
        universe=tuple(raw.get("universe") or INSTS),
        lever=float(raw.get("lever") or 10),
        margin_frac_per_level=float(raw.get("margin_frac_per_level") or 0.10),
        seed_equity=float(raw.get("seed_equity") or 500.0),
        fee_maker=float(raw.get("fee_maker") or 0.0002),
        fee_taker=float(raw.get("fee_taker") or 0.0005),
        place_hhmm_bj=(int(hh[0]), int(hh[1])),
        funding_hhmm_bj=(int(fh[0]), int(fh[1])),
        max_hold_ms=int(raw.get("max_hold_ms") or 86_400_000),
        atr_period=int(raw.get("atr_period") or 14),
        atr_bar=str(raw.get("atr_bar") or "4H"),
        atr_thresholds_pct=dict(raw["atr_thresholds_pct"]),
        f2a_mult=dict(raw.get("f2a_mult") or {"low": 1.5, "mid": 1.0, "high": 0.5}),
        f29a_resonance_mult=float(raw.get("f29a_resonance_mult") or 1.2),
        swing_4h=dict(raw.get("swing_4h") or {"lb": 2, "lookback": 30}),
        swing_1h=dict(raw.get("swing_1h") or {"lb": 2, "lookback": 48}),
        near_resist_mult=float(raw.get("near_resist_mult") or 1.002),
        near_support_mult=float(raw.get("near_support_mult") or 0.998),
        far_min_atr_sep=float(raw.get("far_min_atr_sep") or 0.6),
        far_fallback_atr=float(raw.get("far_fallback_atr") or 1.5),
        ladder_offsets_atr={k: list(v) for k, v in raw["ladder_offsets_atr"].items()},
        ladder_include_far={k: bool(v) for k, v in raw["ladder_include_far"].items()},
        sl_atr_mult={k: dict(v) for k, v in raw["sl_atr_mult"].items()},
        tp_r_mult=dict(raw.get("tp_r_mult") or {"t1": 1.5, "t2": 2.5}),
        tp_t1_frac=float(raw.get("tp_t1_frac") or 0.5),
        tp_skip_t1=bool(raw["tp_skip_t1"] if "tp_skip_t1" in raw else False),
        be_at_r=float(raw.get("be_at_r") if raw.get("be_at_r") is not None else 0.0),
        trend_filter_abs_pct=float(raw.get("trend_filter_abs_pct") or 0.05),
        trend_filter_mode=str(raw.get("trend_filter_mode") or "counter").lower(),
        bj_tz_offset_hours=int(raw.get("bj_tz_offset_hours") or 8),
        exit_slip=float(raw.get("exit_slip") if raw.get("exit_slip") is not None else 0.0),
        size_from_mtm=bool(
            raw["size_from_mtm"] if "size_from_mtm" in raw else True
        ),
        margin_lock=bool(raw["margin_lock"] if "margin_lock" in raw else True),
        min_margin_fill_frac=float(
            raw.get("min_margin_fill_frac")
            if raw.get("min_margin_fill_frac") is not None
            else 0.05
        ),
    )
