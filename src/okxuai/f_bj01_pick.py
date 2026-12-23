# -*- coding: utf-8 -*-
"""bj01 post-dominate pick policy (BT + live parity).

max_pool_rank: after head-skip, only keep pool_rank <= N (0-based).
  N=1 → keep r0+r1; do not pad with r2+ to fill wave slots.

min_score_share5: keep pick only if score / sum(top5 scores on its side pool) >= thr.
"""
from __future__ import annotations

from typing import Sequence

Row = tuple  # (score, side, inst, rr, o, h, l, vol)


def slice_pool_by_max_rank(
    pool: Sequence[Row],
    *,
    skip_head: int = 0,
    max_pool_rank: int = -1,
) -> list[Row]:
    """Return pool rows after head-skip, capped to ranks 0..max_pool_rank.

    max_pool_rank < 0 → no rank cap (only head-skip applies via caller slice).
    """
    sk = max(0, int(skip_head or 0))
    rows = list(pool or [])[sk:]
    if int(max_pool_rank) < 0:
        return rows
    take = int(max_pool_rank) + 1
    return rows[:take]


def score_share5(row: Row, pool: Sequence[Row]) -> float:
    top = list(pool or [])[:5]
    s5 = sum(float(r[0]) for r in top) or 1.0
    return float(row[0]) / float(s5)


def filter_min_score_share5(
    picks: Sequence[Row],
    *,
    pool_l: Sequence[Row],
    pool_s: Sequence[Row],
    min_share: float,
) -> tuple[list[Row], int]:
    """Drop picks with score_share5 < min_share. Returns (kept, n_skipped)."""
    thr = float(min_share or 0.0)
    if thr <= 0 or not picks:
        return list(picks), 0
    pl = list(pool_l or [])
    ps = list(pool_s or [])
    kept: list[Row] = []
    n_sk = 0
    for r in picks:
        side = str(r[1] or "").lower()
        pool = pl if side == "long" else ps if side == "short" else (
            sorted(list(pl) + list(ps), key=lambda x: float(x[0]), reverse=True)
        )
        if score_share5(r, pool) + 1e-15 < thr:
            n_sk += 1
            continue
        kept.append(r)
    return kept, n_sk
