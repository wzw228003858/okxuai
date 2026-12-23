"""Smoke: stable structure_id on rail move + TP/SL helpers + reverse handover."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.live_common import rails_moved, structure_sl_px, structure_tp_px
from okxuai.structure import StructureKind, StructureState
from okxuai.structure_detect import _sid, _finalize
from okxuai.structure_handover import decide_handover


def main() -> None:
    a = _sid(StructureKind.CHANNEL_UP, 100, detect_i=120, subkind="mild")
    b = _sid(StructureKind.CHANNEL_UP, 100, detect_i=120, subkind="mild")
    assert a == b
    # bounds must not appear in id
    assert "2700" not in a and ":" in a

    st = StructureState(
        kind=StructureKind.CHANNEL_UP,
        start_i=100,
        detect_i=120,
        pred_low=2700,
        pred_high=2760,
        pred_mid=2730,
        subkind="mild",
        slope_low=0.5,
        slope_high=0.5,
        init_low=2700,
        init_high=2760,
        anchor_i=120,
    )
    _finalize(st)
    sid0 = st.structure_id
    st.pred_low = 2694.0
    st.pred_high = 2768.0
    _finalize(st)
    assert st.structure_id == sid0, (sid0, st.structure_id)

    st2 = StructureState.from_dict(st.to_dict())
    st2.pred_low = 2690.0
    st2.pred_high = 2775.0
    assert rails_moved(st, st2, eps=0.5)

    tp = structure_tp_px(st2, side="buy", last=2705.0, tp_frac=0.7, take_profit=14.0)
    sl = structure_sl_px(st2, side="buy", last=2705.0)
    assert tp > 2705.0, tp
    assert sl < st2.pred_low, (sl, st2.pred_low)

    up = StructureState(
        kind=StructureKind.CHANNEL_UP,
        structure_id="cu:1",
        pred_low=2700,
        pred_high=2760,
        pred_mid=2730,
    )
    down = StructureState(
        kind=StructureKind.CHANNEL_DOWN,
        structure_id="cd:1",
        pred_low=2690,
        pred_high=2750,
        pred_mid=2720,
    )
    ho = decide_handover(
        up, down, last=2720.0, positions=[{"pos": "1", "posSide": "long"}]
    )
    assert ho.reason == "direction_reverse" and ho.flatten and ho.continue_place, ho

    print("rails_update smoke ok", sid0, "tp", tp, "sl", sl)


if __name__ == "__main__":
    main()
