#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backfill max drawdown % from existing daily CSVs (no re-run)."""
from __future__ import annotations

import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"

_DD_CACHE: dict[str, float | None] = {}


def max_dd_from_daily(path: str | Path) -> float | None:
    """Read 累计最大回撤% from daily CSV (last row = window max)."""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    key = str(p.resolve()) if p.exists() else str(p)
    if key in _DD_CACHE:
        return _DD_CACHE[key]
    if not p.exists():
        _DD_CACHE[key] = None
        return None
    try:
        with p.open(encoding="utf-8-sig", newline="") as f:
            rows = csv.reader(f)
            header = next(rows, None)
            if not header:
                _DD_CACHE[key] = None
                return None
            idx = None
            for i, h in enumerate(header):
                hs = str(h)
                if "回撤" in hs:
                    idx = i
                    break
            if idx is None and len(header) >= 6:
                # engine schema: col5 = 累计最大回撤%
                idx = 5
            last: float | None = None
            for row in rows:
                if idx is None or len(row) <= idx:
                    continue
                try:
                    last = float(row[idx])
                except (TypeError, ValueError):
                    continue
            _DD_CACHE[key] = last
            return last
    except Exception:
        _DD_CACHE[key] = None
        return None


def find_daily_for(variant: str, month: str, srcs: list[str] | None = None) -> Path | None:
    """Prefer daily listed in srcs; else newest matching *_{variant}_{month}_daily.csv."""
    for s in srcs or []:
        sp = Path(s)
        if not sp.is_absolute():
            sp = ROOT / sp
        name = sp.name.lower()
        if name.endswith("_daily.csv") and variant in sp.name and month in sp.name:
            if sp.exists():
                return sp
        # src may be json next to daily
        if name.endswith(".json"):
            cand = FLOW / f"{sp.stem}_{variant}_{month}_daily.csv"
            if cand.exists():
                return cand
            # stem already includes variant_month sometimes
            alt = FLOW / f"{sp.stem}_daily.csv"
            if alt.exists() and variant in alt.name and month in alt.name:
                return alt
    # glob fallback
    hits = sorted(
        FLOW.glob(f"*_{variant}_{month}_daily.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return hits[0] if hits else None


def attach_dd(cell: dict, variant: str, month: str) -> dict:
    """Return cell with dd filled when recoverable from daily CSV."""
    out = dict(cell)
    if out.get("dd") is not None:
        return out
    daily = find_daily_for(variant, month, list(out.get("src") or []))
    if daily is None:
        return out
    dd = max_dd_from_daily(daily)
    if dd is None:
        return out
    out["dd"] = float(dd)
    srcs = list(out.get("src") or [])
    rel = str(daily.resolve().relative_to(ROOT)).replace("\\", "/")
    if rel not in srcs:
        srcs.append(rel)
    out["src"] = srcs
    return out


def fmt_eq_dd(
    eq: float,
    dd: float | None,
    eq_legacy: float | None = None,
    dd_legacy: float | None = None,
    eq_retest: float | None = None,
    dd_retest: float | None = None,
) -> str:
    """Format cell.

    Preferred: `eq/eq_retest` (old left, retest right; overwrite retest only).
    Legacy sidefix: `eq_legacy/eq` when eq_retest absent.
    """
    def _one(e: float, d: float | None) -> str:
        if d is None:
            return f"{e:.1f}"
        return f"{e:.1f}({d:.1f})"

    if eq_retest is not None:
        return f"{_one(eq, dd)}/{_one(float(eq_retest), dd_retest)}"
    if eq_legacy is not None:
        return f"{_one(float(eq_legacy), dd_legacy)}/{_one(eq, dd)}"
    return _one(eq, dd)


def chain_compound(eqs: list[float], eq0: float = 500.0) -> float | None:
    """Chain monthly book returns: each month is independent seed eq0.

    compound = eq0 * Π (eq_i / eq0)  over months that have data, in column order.
    Missing months are skipped (do not multiply).
    """
    if not eqs or eq0 <= 0:
        return None
    prod = 1.0
    for e in eqs:
        if e is None:
            continue
        prod *= float(e) / float(eq0)
    return float(eq0) * prod


def month_chunks(months: list[str], size: int = 6) -> list[list[str]]:
    """Split month spine into narrower table chunks (default 6 cols)."""
    if size <= 0:
        return [list(months)]
    return [months[i : i + size] for i in range(0, len(months), size)]
