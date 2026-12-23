"""F / board-crush major-up entry policies — one kind per run.

Each ledger cool column (1s / ugs / ugl / ull / uls) lives in its own module.
Edit one file to change one variant; do not add mutually exclusive bools
back onto simulate_6slot / LiveBoardConfig.

Usage
-----
BT fill::

    from okxuai.f_major_up import get_spec, apply_spec_to_bt_kwargs
    kw = apply_spec_to_bt_kwargs(base_a, get_spec(\"ugs\"))

Engine::

    from okxuai.f_major_up import resolve_major_up_policy
    pol = resolve_major_up_policy(major_up_policy=\"ugl\", ...)
"""
from __future__ import annotations

from . import thr_no_entry, thr_no_entry_1s, ugl, ugl_dom, ugs, ull, uls
from .spec import (
    OFF,
    MajorUpSpec,
    PolicyKind,
    apply_spec_to_bt_kwargs,
    resolve_major_up_policy,
)

REGISTRY: dict[str, MajorUpSpec] = {
    "off": OFF,
    thr_no_entry.KIND: thr_no_entry.SPEC,
    thr_no_entry_1s.KIND: thr_no_entry_1s.SPEC,
    ugs.KIND: ugs.SPEC,
    ugl.KIND: ugl.SPEC,
    ull.KIND: ull.SPEC,
    uls.KIND: uls.SPEC,
    ugl_dom.KIND: ugl_dom.SPEC,
}

# Ledger fill kinds that use majors fine track (1m / 1s HTTP)
FINE_KINDS: frozenset[str] = frozenset(
    {"1m", "1s", "ugs", "ugl", "ull", "uls", "ugl_dom"}
)


def get_spec(kind: str) -> MajorUpSpec:
    k = str(kind or "off").strip().lower()
    if k not in REGISTRY:
        raise KeyError(f"unknown major_up kind {kind!r}; known={sorted(REGISTRY)}")
    return REGISTRY[k]


def known_kinds() -> list[str]:
    return sorted(k for k in REGISTRY if k != "off")


__all__ = [
    "OFF",
    "FINE_KINDS",
    "MajorUpSpec",
    "PolicyKind",
    "REGISTRY",
    "apply_spec_to_bt_kwargs",
    "get_spec",
    "known_kinds",
    "resolve_major_up_policy",
    "thr_no_entry",
    "thr_no_entry_1s",
    "ugl",
    "ugl_dom",
    "ugs",
    "ull",
    "uls",
]
