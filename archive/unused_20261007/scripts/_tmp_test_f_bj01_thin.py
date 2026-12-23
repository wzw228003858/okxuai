# -*- coding: utf-8 -*-
"""Sanity: full-pool vol cut vs pick-of-3 bug; mild skip refill."""
from __future__ import annotations

from okxuai.f_bj01_thin import apply_skip_mild_thin, thin_insts_by_vol


def _row(score, side, inst, rr, vol):
    return (score, side, inst, rr, 1.0, 1.0, 1.0, vol)


def main() -> None:
    # Many low-vol in universe → full median low; among 3 picks HEAD is mid → pick-median marks HEAD thin.
    pool_l = [
        _row(0.20, "long", "HEAD", 0.15, 50e6),
        _row(0.12, "long", "MILD_THIN", 0.05, 8e6),
        _row(0.11, "long", "NEXT", 0.08, 60e6),
        _row(0.10, "long", "PAD", 0.07, 80e6),
    ] + [_row(0.05, "long", f"L{i}", 0.03, 20e6) for i in range(12)]
    pool_s = [_row(0.09, "short", "S1", -0.06, 70e6)]
    picks = [pool_l[0], pool_l[1], pool_l[2]]  # HEAD, MILD_THIN, NEXT

    thin_buggy = thin_insts_by_vol(picks, picks, vol_pct=0.5)
    assert "HEAD" in thin_buggy, thin_buggy
    thin = thin_insts_by_vol(picks, pool_l + pool_s, vol_pct=0.5)
    assert "HEAD" not in thin, thin
    assert "MILD_THIN" in thin, thin

    kept, n_sk = apply_skip_mild_thin(
        picks,
        pool_l=pool_l,
        pool_s=pool_s,
        n_cap=3,
        open_insts=[],
        dominate_side="long",
        pad_other=True,
        vol_pct=0.5,
        mild_ar=0.10,
    )
    insts = [r[2] for r in kept]
    assert "MILD_THIN" not in insts, insts
    assert "HEAD" in insts, insts
    assert "NEXT" in insts or "PAD" in insts, insts
    assert n_sk >= 1, n_sk
    assert len(kept) == 3, kept
    print("OK f_bj01_thin", insts, "n_sk", n_sk)


if __name__ == "__main__":
    main()
