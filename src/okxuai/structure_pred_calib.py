"""
Calibrate forward structure prediction from realized error.

History fit stays as-is; only bars ahead of the snapshot index get
slope shrink + pad scale so "延伸预测" tracks reality better.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .paths import app_root
from .structure import StructureState

_CALIB: Optional["PredCalib"] = None
_CALIB_MTIME: float = 0.0


@dataclass
class PredCalib:
    pad_scale: float = 1.0
    slope_shrink: float = 1.0
    # horizon (bars ahead) → slope multiplier
    shrink_by_h: dict[str, float] = field(
        default_factory=lambda: {"1": 1.0, "2": 0.95, "3": 0.9, "4": 0.85, "6": 0.8}
    )
    target_contain_h3: float = 0.80
    notes: str = ""
    updated_at: float = 0.0

    def shrink_for(self, horizon: int) -> float:
        if horizon <= 0:
            return 1.0
        key = str(int(horizon))
        if key in self.shrink_by_h:
            return float(self.shrink_by_h[key])
        # interpolate / clamp to nearest
        hs = sorted(int(k) for k in self.shrink_by_h.keys())
        if not hs:
            return float(self.slope_shrink)
        if horizon <= hs[0]:
            return float(self.shrink_by_h[str(hs[0])])
        if horizon >= hs[-1]:
            return float(self.shrink_by_h[str(hs[-1])])
        for a, b in zip(hs, hs[1:]):
            if a <= horizon <= b:
                wa = float(self.shrink_by_h[str(a)])
                wb = float(self.shrink_by_h[str(b)])
                t = (horizon - a) / max(b - a, 1)
                return wa + (wb - wa) * t
        return float(self.slope_shrink)


def calib_path() -> Path:
    return app_root() / "runs" / "pred_calib.json"


def save_calib(calib: PredCalib) -> Path:
    calib.updated_at = time.time()
    path = calib_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(calib), indent=2, ensure_ascii=False), encoding="utf-8")
    global _CALIB, _CALIB_MTIME
    _CALIB = calib
    _CALIB_MTIME = path.stat().st_mtime
    return path


def load_calib(*, force: bool = False) -> PredCalib:
    global _CALIB, _CALIB_MTIME
    path = calib_path()
    if not path.exists():
        return PredCalib()
    try:
        mtime = path.stat().st_mtime
    except Exception:
        mtime = 0.0
    if not force and _CALIB is not None and mtime == _CALIB_MTIME:
        return _CALIB
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        c = PredCalib(
            pad_scale=float(raw.get("pad_scale", 1.0) or 1.0),
            slope_shrink=float(raw.get("slope_shrink", 1.0) or 1.0),
            shrink_by_h=dict(raw.get("shrink_by_h") or {}),
            target_contain_h3=float(raw.get("target_contain_h3", 0.80) or 0.80),
            notes=str(raw.get("notes") or ""),
            updated_at=float(raw.get("updated_at") or 0.0),
        )
        if not c.shrink_by_h:
            c.shrink_by_h = {"1": 1.0, "2": 0.95, "3": c.slope_shrink, "4": c.slope_shrink, "6": c.slope_shrink}
        _CALIB = c
        _CALIB_MTIME = mtime
        return c
    except Exception:
        return PredCalib()


def apply_forward_bounds(
    state: StructureState,
    j: int,
    *,
    from_i: int,
    calib: Optional[PredCalib] = None,
    last_px: Optional[float] = None,
) -> tuple[float, float]:
    """
    Predict rails at bar j using state fitted as of from_i.
    Horizon h = j - from_i; apply slope shrink + pad widen for h>0.

    Hard sanity: mid cannot rocket away from the tip (kills vertical '扎针' forecasts).
    """
    calib = calib or load_calib()
    h = int(j - from_i)
    lo0, hi0 = (
        state.bounds_at(from_i)
        if state.kind.is_channel and state.anchor_i >= 0
        else (float(state.pred_low), float(state.pred_high))
    )
    mid0 = (lo0 + hi0) / 2.0
    half0 = max((hi0 - lo0) / 2.0, 0.5)
    if h <= 0:
        return lo0, hi0

    if not state.kind.is_channel or state.anchor_i < 0:
        lo, hi = lo0, hi0
    else:
        shrink = calib.shrink_for(h)
        # steeper living slope → stronger damp on forward
        raw_s = abs(float(state.slope_low) or 0.0)
        if raw_s > 0.45:
            shrink *= 0.45
        elif raw_s > 0.30:
            shrink *= 0.70
        s_lo = float(state.slope_low) * shrink
        s_hi = float(state.slope_high) * shrink
        # mid move from tip only (not from ancient anchor) — prevents 扎针
        max_mid_move = max(half0 * 0.50, 6.0) * min(h, 6) / 6.0
        d_mid = 0.5 * (s_lo + s_hi) * float(h)
        if d_mid > max_mid_move:
            d_mid = max_mid_move
        elif d_mid < -max_mid_move:
            d_mid = -max_mid_move
        mid = mid0 + d_mid
        half = half0
        lo, hi = mid - half, mid + half

    if h > 0 and abs(float(calib.pad_scale) - 1.0) > 1e-6:
        mid = (lo + hi) / 2.0
        half = (hi - lo) / 2.0 * float(calib.pad_scale)
        # tiny widen with horizon — never trumpet-blast
        half *= 1.0 + min(0.12, 0.02 * max(h - 1, 0))
        half = min(half, half0 * 1.35 + 4.0)
        lo, hi = mid - half, mid + half

    # absolute leash to tip mid / last price
    anchor_px = float(last_px) if last_px is not None else mid0
    leash = max(half0 * 2.2, 18.0)
    mid = (lo + hi) / 2.0
    if mid > anchor_px + leash:
        shift = (anchor_px + leash) - mid
        lo, hi = lo + shift, hi + shift
    elif mid < anchor_px - leash:
        shift = (anchor_px - leash) - mid
        lo, hi = lo + shift, hi + shift

    if hi <= lo:
        return lo0, hi0
    return lo, hi


def calibrated_bounds_at(
    state: StructureState,
    j: int,
    *,
    now_i: Optional[int] = None,
    last_px: Optional[float] = None,
) -> tuple[float, float]:
    """
    Chart/live helper: if j is ahead of now_i (default end_i-1), apply calib.
    """
    if now_i is None:
        now_i = max(0, int(state.end_i) - 1) if state.end_i > 0 else state.anchor_i
    if j <= now_i:
        return state.bounds_at(j)
    return apply_forward_bounds(
        state, j, from_i=int(now_i), calib=load_calib(), last_px=last_px
    )