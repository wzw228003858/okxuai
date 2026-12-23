"""Grid parameter computation for XAU contract grid (friction / range)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class GridParams:
    inst_id: str
    algo_ord_type: str
    min_px: str
    max_px: str
    grid_num: str
    run_type: str
    direction: str
    lever: str
    sz: str
    base_pos: bool
    sl_ratio: str
    last_px: float
    high_7d: float
    low_7d: float
    mode: str

    def to_create_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "instId": self.inst_id,
            "algoOrdType": self.algo_ord_type,
            "maxPx": self.max_px,
            "minPx": self.min_px,
            "gridNum": self.grid_num,
            "runType": self.run_type,
            "direction": self.direction,
            "lever": self.lever,
            "sz": self.sz,
            "basePos": self.base_pos,
            "slRatio": self.sl_ratio,
        }
        return payload

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _f(x: Any) -> float:
    return float(x)


def compute_grid_params(
    candles: list[list],
    last_px: float,
    *,
    inst_id: str = "XAU-USDT-SWAP",
    direction: str = "neutral",
    lever: str = "2",
    sz: str = "100",
    grid_num: int | None = None,
    range_band: float = 0.9,
    sl_ratio: str = "0.1",
    mode: str = "demo",
) -> GridParams:
    """
    Default rule from plan + trend-grid-bot NEUTRAL hints:
    - 7D high/low, shrink to ~90% band around mid
    - ensure last price inside range
    - gridNum 20-40 so per-grid edge covers fees
    """
    highs = [_f(c[2]) for c in candles]
    lows = [_f(c[3]) for c in candles]
    hi = max(highs)
    lo = min(lows)
    mid = (hi + lo) / 2.0
    half = (hi - lo) / 2.0 * range_band
    min_px = mid - half
    max_px = mid + half

    # Keep last inside range with small pad
    pad = (max_px - min_px) * 0.02
    if last_px <= min_px:
        min_px = last_px - pad
    if last_px >= max_px:
        max_px = last_px + pad

    width_pct = (max_px - min_px) / last_px
    # Aim ~0.25%–0.45% per grid for XAU friction after fees
    if grid_num is None:
        target_step = 0.0035
        n = int(round(width_pct / target_step))
        grid_num = max(20, min(40, n))

    # Tick-friendly rounding for XAU (~0.1)
    min_s = f"{min_px:.1f}"
    max_s = f"{max_px:.1f}"

    return GridParams(
        inst_id=inst_id,
        algo_ord_type="contract_grid",
        min_px=min_s,
        max_px=max_s,
        grid_num=str(grid_num),
        run_type="1",
        direction=direction,
        lever=str(lever),
        sz=str(sz),
        base_pos=True,
        sl_ratio=str(sl_ratio),
        last_px=last_px,
        high_7d=hi,
        low_7d=lo,
        mode=mode,
    )


def pick_margin(avail_usdt: float, max_margin: float = 100.0, pct: float = 0.05) -> float:
    if avail_usdt <= 0:
        return min(max_margin, 50.0)
    return max(10.0, min(max_margin, avail_usdt * pct, avail_usdt * 0.95))
