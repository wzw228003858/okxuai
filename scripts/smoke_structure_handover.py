"""Smoke: structure handover on nested / peer / exit + dual-rail keep."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind, StructureState
from okxuai.structure_handover import (
    clip_segment_time_overlaps,
    decide_handover,
    position_compatible,
)


def _st(kind: StructureKind, sid: str, lo: float, hi: float, note: str = "") -> StructureState:
    return StructureState(
        kind=kind,
        structure_id=sid,
        pred_low=lo,
        pred_high=hi,
        pred_mid=(lo + hi) / 2,
        note=note,
    )


def main() -> None:
    outer = _st(StructureKind.DENSE_WIDE, "wide1", 2600, 2680)
    inner = _st(StructureKind.DENSE_TIGHT, "tight1", 2620, 2650, note="nested_prefer")
    long_pos = [{"pos": "1", "posSide": "long"}]
    short_pos = [{"pos": "1", "posSide": "short"}]
    both_pos = [
        {"pos": "1", "posSide": "long"},
        {"pos": "-1", "posSide": "short"},
    ]

    # nested + long near mid of inner → keep
    ho = decide_handover(outer, inner, last=2635.0, positions=long_pos)
    assert ho.mode == "nested", ho
    assert ho.flatten is False, ho
    assert ho.continue_place is True

    # nested + short while price in lower half → incompatible flatten
    ho2 = decide_handover(outer, inner, last=2625.0, positions=short_pos)
    assert ho2.mode == "nested" and ho2.flatten is True, ho2

    # peer replace (no price nest): flatten long if not compatible with channel
    peer = _st(StructureKind.CHANNEL_UP, "cu1", 2700, 2760)
    ho3 = decide_handover(outer, peer, last=2720.0, positions=long_pos)
    assert ho3.mode == "replace" and ho3.continue_place, ho3
    # long is compatible with channel_up → keep
    assert ho3.flatten is False, ho3

    # price-nested kind change (wide→channel inside) treated as nested keep if compatible
    nested_ch = _st(StructureKind.CHANNEL_UP, "cu2", 2610, 2660)
    ho3b = decide_handover(outer, nested_ch, last=2630.0, positions=long_pos)
    assert ho3b.mode == "nested" and not ho3b.flatten, ho3b

    # exit to transition
    dead = StructureState(kind=StructureKind.TRANSITION, structure_id="")
    ho4 = decide_handover(outer, dead, last=2630.0, positions=long_pos)
    assert ho4.mode == "exit" and ho4.flatten and not ho4.continue_place, ho4

    # same structure_id + rails drift → none (TP/SL amend path, not flatten)
    cu_a = _st(StructureKind.CHANNEL_UP, "cu:same", 2700, 2760)
    cu_b = _st(StructureKind.CHANNEL_UP, "cu:same", 2695, 2768)
    ho_same = decide_handover(cu_a, cu_b, last=2720.0, positions=long_pos)
    assert ho_same.mode == "none", ho_same

    # channel direction reverse: keep if inventory still fits dual-rail
    cd = _st(StructureKind.CHANNEL_DOWN, "cd:flip", 2690, 2750)
    ho_rev = decide_handover(cu_a, cd, last=2720.0, positions=long_pos)
    assert ho_rev.mode == "replace" and ho_rev.continue_place, ho_rev
    assert ho_rev.flatten is False, ho_rev  # long allowed on channel_down dual-rail

    # tip structure_id churn + short on channel_up → KEEP (was the live bleed bug)
    cu_c = _st(StructureKind.CHANNEL_UP, "cu:churn2", 2698, 2762)
    ho_short = decide_handover(cu_a, cu_c, last=2755.0, positions=short_pos)
    assert ho_short.mode == "none" and not ho_short.flatten, ho_short

    # same id + short on channel_up → keep (dual-rail)
    ho_keep_s = decide_handover(cu_a, cu_b, last=2750.0, positions=short_pos)
    assert ho_keep_s.mode == "none" and not ho_keep_s.flatten, ho_keep_s

    # both sides open on channel_up → keep (was both_sides_open flatten)
    ho_both = decide_handover(cu_a, cu_b, last=2730.0, positions=both_pos)
    assert ho_both.mode == "none" and not ho_both.flatten, ho_both
    ok_both, why_both = position_compatible(cu_b, last=2730.0, positions=both_pos)
    assert ok_both and "long" in why_both and "short" in why_both, (ok_both, why_both)

    # dense mid-cross: long above mid → flatten
    dm = _st(StructureKind.DENSE_MID, "dm1", 2700, 2760)
    ho_dense = decide_handover(dm, dm, last=2755.0, positions=long_pos)
    assert ho_dense.mode == "replace" and "inventory_mismatch" in ho_dense.reason, ho_dense

    ok, why = position_compatible(nested_ch, last=2630.0, positions=long_pos)
    assert ok and "long" in why, (ok, why)
    ok2, why2 = position_compatible(nested_ch, last=2655.0, positions=short_pos)
    assert ok2 and "short" in why2, (ok2, why2)

    # chart time clip
    segs = [
        {
            "tradable": True,
            "structure_id": "a",
            "time_start": 100,
            "time_end": 200,
            "low": 2600,
            "high": 2680,
            "start_i": 0,
            "end_i": 10,
        },
        {
            "tradable": True,
            "structure_id": "b",
            "time_start": 150,
            "time_end": 250,
            "low": 2620,
            "high": 2650,
            "start_i": 5,
            "end_i": 15,
        },
    ]
    clipped = clip_segment_time_overlaps(segs)
    assert len(clipped) == 2
    assert clipped[0]["time_end"] == 150, clipped[0]
    assert clipped[0].get("clipped_overlap") is True
    assert clipped[1]["time_start"] == 150

    print("handover smoke ok")


if __name__ == "__main__":
    main()
