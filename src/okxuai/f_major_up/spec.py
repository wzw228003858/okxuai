"""Exclusive major-up (day-open thr) entry policies.

Ledger kinds share *one* active policy per run. Do not stack
major_up_short_gainers + major_up_long_* flags — that was the shit-mountain.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

PolicyKind = Literal["off", "1m", "1s", "ugs", "ugl", "ull", "uls", "ugl_dom"]


# Recommend / BT may still ship legacy bools; map them → one kind.
_LEGACY_FLAG_TO_KIND: tuple[tuple[str, PolicyKind], ...] = (
    ("major_up_short_gainers", "ugs"),
    ("major_up_long_gainers", "ugl"),
    ("major_up_long_losers", "ull"),
)


@dataclass(frozen=True)
class MajorUpSpec:
    """Immutable behavior for one ledger kind after majors_thr_long@day_open."""

    kind: PolicyKind
    # Human label for logs / ledger cool column
    label: str
    # Baseline: sticky day, open nothing
    thr_no_entry: bool = False
    # Side-track freeze board
    freeze: bool = False
    # True → 涨幅榜; False → 跌幅榜 (only when freeze)
    long_board: bool = True
    entry_side: str = "short"  # long | short
    # Write hedge_flow_side=long so majors_align tight does not block longs
    write_side_long: bool = False
    # When set, override flat_short_on_major_up for this run (None = leave base)
    flat_short_on_major_up: bool | None = None
    # Force flip stub off when this side-track owns the day
    force_flip_long_off: bool = False
    # try_enter / live regime tag
    regime: str = ""
    # ugl_dom: only freeze+long when 冻涨可开 count&amp > 冻跌可开; else thr_no_entry
    dominate_gainer_vs_loser: bool = False

    @property
    def freeze_mode(self) -> str:
        """Live state day_up_freeze_mode token; empty when not a freeze track."""
        if not self.freeze:
            return ""
        return self.kind  # ugs | ugl | ull | uls | ugl_dom


OFF = MajorUpSpec(kind="off", label="off (no day-up track)")


def _count_legacy_tracks(flags: dict[str, Any]) -> list[PolicyKind]:
    hit: list[PolicyKind] = []
    for key, kind in _LEGACY_FLAG_TO_KIND:
        if bool(flags.get(key)):
            hit.append(kind)
    return hit


def _default_registry() -> dict[str, MajorUpSpec]:
    # Local imports avoid circular import with package __init__.
    from . import thr_no_entry, thr_no_entry_1s, ugl, ugl_dom, ugs, ull, uls

    return {
        "off": OFF,
        thr_no_entry.KIND: thr_no_entry.SPEC,
        thr_no_entry_1s.KIND: thr_no_entry_1s.SPEC,
        ugs.KIND: ugs.SPEC,
        ugl.KIND: ugl.SPEC,
        ull.KIND: ull.SPEC,
        uls.KIND: uls.SPEC,
        ugl_dom.KIND: ugl_dom.SPEC,
    }


def resolve_major_up_policy(
    *,
    major_up_policy: str = "",
    major_up_short_gainers: bool = False,
    major_up_long_gainers: bool = False,
    major_up_long_losers: bool = False,
    major_up_thr_no_entry: bool = False,
    registry: dict[str, MajorUpSpec] | None = None,
) -> MajorUpSpec:
    """Pick exactly one policy. Explicit major_up_policy wins over legacy bools."""
    reg = registry if registry is not None else _default_registry()
    raw = str(major_up_policy or "").strip().lower()
    if raw in {"", "0", "false", "none", "off"}:
        raw = ""
    if raw:
        if raw not in reg:
            raise ValueError(
                f"unknown major_up_policy={raw!r}; known={sorted(reg)}"
            )
        return reg[raw]

    flags = {
        "major_up_short_gainers": major_up_short_gainers,
        "major_up_long_gainers": major_up_long_gainers,
        "major_up_long_losers": major_up_long_losers,
    }
    tracks = _count_legacy_tracks(flags)
    if len(tracks) > 1:
        raise ValueError(
            "multiple major_up_* track flags set "
            f"{tracks}; pass major_up_policy= one of "
            f"{sorted(k for k in reg if k != 'off')}"
        )
    if len(tracks) == 1:
        return reg[tracks[0]]
    if major_up_thr_no_entry:
        return reg["1m"]
    return reg["off"]

def apply_spec_to_bt_kwargs(base: dict[str, Any], spec: MajorUpSpec) -> dict[str, Any]:
    """Build simulate_6slot kwargs for one exclusive policy (no flag soup)."""
    out = dict(base)
    out["major_up_policy"] = spec.kind
    # Clear legacy track bools so a later merge cannot re-stack tracks.
    out["major_up_short_gainers"] = False
    out["major_up_long_gainers"] = False
    out["major_up_long_losers"] = False
    out["major_up_thr_no_entry"] = bool(spec.thr_no_entry)
    # Only force-off flip stub for freeze side-tracks; baseline keeps caller flip.
    if spec.force_flip_long_off:
        out["major_up_flip_long"] = False
    if spec.flat_short_on_major_up is not None:
        out["flat_short_on_major_up"] = bool(spec.flat_short_on_major_up)
    if spec.kind != "off":
        out["_majors_fine"] = True
        # 1s appendix track keeps 1s bar; living 1m + side-tracks use 1m.
        out["majors_maps_bar_ms"] = 1_000 if spec.kind == "1s" else 60_000
    return out
