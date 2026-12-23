# -*- coding: utf-8 -*-
"""bj01 thin-head policy (BT + live parity).

skip_mild_thin: after dominate, drop picks that are thin-vol AND mild |rr|;
refill from pools without flipping the dominate side.

size_thin: mark thin-vol picks for half-size (caller applies margin).

Vol cut is computed on the **full scored pools** (pool_l∪pool_s), never on the
tiny n_cap pick list (that was a bug: median-of-3 marked almost everything thin).
"""
from __future__ import annotations

from typing import Any, Iterable, Sequence


Row = tuple  # (score, side, inst, rr, o, h, l, vol) — BT/live bj01 pool row


def _vol_cut(universe: Sequence[Row], vol_pct: float) -> float | None:
    vols = [float(r[7]) for r in universe if float(r[7] or 0) > 0]
    if not vols:
        return None
    vs = sorted(vols)
    pct = min(0.95, max(0.05, float(vol_pct)))
    idx = max(0, min(len(vs) - 1, int(round((len(vs) - 1) * pct))))
    return float(vs[idx])


def _is_thin_mild(row: Row, *, vol_cut: float, mild_ar: float) -> bool:
    vol = float(row[7] or 0)
    ar = abs(float(row[3] or 0))
    if vol <= 0:
        return False
    if vol > vol_cut + 1e-12:
        return False
    return ar < float(mild_ar) + 1e-15


def thin_insts_by_vol(
    picks: Sequence[Row],
    universe: Sequence[Row],
    *,
    vol_pct: float = 0.5,
) -> set[str]:
    """Insts in picks whose vol ≤ universe vol-cut (size_thin marking)."""
    cut = _vol_cut(universe, vol_pct)
    if cut is None:
        return set()
    out: set[str] = set()
    for r in picks:
        vol = float(r[7] or 0)
        if vol > 0 and vol <= cut + 1e-12:
            out.add(str(r[2]))
    return out


def audit_thin_vol_cut(
    picks: Sequence[Row],
    universe: Sequence[Row],
    *,
    vol_pct: float = 0.5,
    n_cap: int = 0,
) -> list[str]:
    """Runtime bug sniffers for thin vol-cut. Empty = ok.

    Catches the old median-of-n_cap bug: cut must use full pool, not picks.
    """
    bugs: list[str] = []
    want = max(0, int(n_cap) or len(picks))
    univ = list(universe or [])
    pk = list(picks or [])
    if not pk:
        return bugs
    # Policy smell: gate后全池太小 → 分位≈在 picks 上切，mild_thin 不可靠（非接线错误）。
    if len(univ) < max(8, want * 3):
        bugs.append(
            f"thin_cut_unreliable n_univ={len(univ)} n_cap={want} "
            "(pool after gate too small for vol percentile)"
        )
    # Wiring bug: caller passed picks as universe (old median-of-3).
    thin_univ = thin_insts_by_vol(pk, univ, vol_pct=vol_pct)
    thin_pick = thin_insts_by_vol(pk, pk, vol_pct=vol_pct)
    if len(univ) <= len(pk) + 1:
        bugs.append(
            f"universe_le_picks n_univ={len(univ)} n_picks={len(pk)} "
            "(likely cut-on-picks bug)"
        )
    elif (
        len(univ) >= max(8, want * 3)
        and len(thin_pick) >= max(2, len(pk) - 1)
        and len(thin_univ) < len(thin_pick)
    ):
        bugs.append(
            f"pick_median_marks_almost_all thin_pick={sorted(thin_pick)} "
            f"thin_univ={sorted(thin_univ)}"
        )
    return bugs


def apply_skip_mild_thin(
    picks: Sequence[Row],
    *,
    pool_l: Sequence[Row],
    pool_s: Sequence[Row],
    n_cap: int,
    open_insts: Iterable[str],
    dominate_side: str | None,
    pad_other: bool = True,
    vol_pct: float = 0.5,
    mild_ar: float = 0.10,
) -> tuple[list[Row], int]:
    """Filter mild+thin from picks; refill to n_cap. Returns (picks, n_skipped)."""
    want = max(0, int(n_cap))
    if want <= 0 or not picks:
        return list(picks), 0
    universe = list(pool_l) + list(pool_s)
    cut = _vol_cut(universe, vol_pct)
    if cut is None:
        return list(picks)[:want], 0

    n_skip = 0
    kept: list[Row] = []
    for r in picks:
        if _is_thin_mild(r, vol_cut=cut, mild_ar=mild_ar):
            n_skip += 1
            continue
        kept.append(r)

    if len(kept) >= want:
        return kept[:want], n_skip

    side = str(dominate_side or "").lower()
    if side == "long":
        primary, other = list(pool_l), list(pool_s) if pad_other else []
    elif side == "short":
        primary, other = list(pool_s), list(pool_l) if pad_other else []
    else:
        primary = sorted(universe, key=lambda x: float(x[0]), reverse=True)
        other = []

    seen = {str(r[2]) for r in kept} | {str(x) for x in open_insts if str(x)}
    rest = list(primary) + sorted(other, key=lambda x: float(x[0]), reverse=True)
    for r in rest:
        inst = str(r[2])
        if not inst or inst in seen:
            continue
        if _is_thin_mild(r, vol_cut=cut, mild_ar=mild_ar):
            n_skip += 1
            continue
        kept.append(r)
        seen.add(inst)
        if len(kept) >= want:
            break
    return kept[:want], n_skip
