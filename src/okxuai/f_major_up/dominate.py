"""Freeze-board dominate compare for ugl_dom.

When majors day-open thr long is hit, compare gate-passing
冻涨榜可开多 vs 冻跌榜可开空.
"""
from __future__ import annotations


def gainer_long_dominates(
    n_long: int,
    amp_long: float,
    n_short: int,
    amp_short: float,
    *,
    amp_ratio: float = 1.0,
    count_margin: int = 0,
) -> bool:
    """True iff tradeable longs clearly beat tradeable shorts.

    Amplitude = sum of |open-Nh ret| over gate-passing picks (same as 可开).
    Defaults: count strictly greater, and amplitude strictly greater.
    amp_ratio>1 requires long amplitude to clear short amplitude by that multiple.
    count_margin>0 requires long count to lead by more than 1 (margin 1 → lead by 2).
    """
    nl = int(n_long)
    ns = int(n_short)
    al = float(amp_long)
    as_ = float(amp_short)
    if nl <= 0:
        return False
    ratio = max(1.0, float(amp_ratio or 1.0))
    margin = max(0, int(count_margin or 0))
    return nl > ns + margin and al > as_ * ratio + 1e-12


def freeze_board_side(
    n_long: int,
    amp_long: float,
    n_short: int,
    amp_short: float,
    *,
    amp_ratio: float = 2.0,
) -> str | None:
    """双向冻榜：返回 ``long`` / ``short`` / ``None``（中间不开）。

    多：涨幅和 > 空跌幅和×ratio，且多可开数 ≥ 空可开数。
    空：跌幅和 > 多涨幅和×ratio，且空可开数 ≥ 多可开数。
    两边都过或都不过 → None。
    """
    nl = int(n_long)
    ns = int(n_short)
    al = float(amp_long)
    as_ = float(amp_short)
    ratio = max(1.0, float(amp_ratio or 1.0))
    long_ok = nl > 0 and nl >= ns and al > as_ * ratio + 1e-12
    short_ok = ns > 0 and ns >= nl and as_ > al * ratio + 1e-12
    if long_ok and not short_ok:
        return "long"
    if short_ok and not long_ok:
        return "short"
    return None


def pick_rr(row: object, *, rr_index: int | None = None) -> float:
    """Extract |ret| from a pick row.

    Live ``_pick_board`` rows are ``(inst, px, rr)``.
    BT bj01 scored rows are ``(score, side, inst, rr, ...)``.
    Plain ``(inst, rr, ...)`` keeps rr at index 1.
    """
    if not isinstance(row, (tuple, list)):
        return abs(float(row))  # type: ignore[arg-type]
    if rr_index is not None:
        return abs(float(row[rr_index]))
    if isinstance(row[0], str) and len(row) >= 3:
        return abs(float(row[2]))
    if len(row) >= 4 and not isinstance(row[0], str):
        return abs(float(row[3]))
    return abs(float(row[1]))


def pick_amp(picks: list, *, rr_index: int | None = None) -> float:
    """Sum |rr| from pick rows (see ``pick_rr``)."""
    total = 0.0
    for row in picks or []:
        try:
            total += pick_rr(row, rr_index=rr_index)
        except Exception:
            continue
    return total
