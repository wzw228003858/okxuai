"""Smoke: reject flying steep channels; runaway breaks when price leaves rails."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind, StructureState
from okxuai.structure_detect import (
    MAX_CHANNEL_SLOPE,
    discover,
    update_structure,
    _tip_provisional,
)


def _crash_then_flat(n: int = 80) -> list[list[str]]:
    """Sharp dump then sideways — old algo drew a flying steep down channel."""
    rows: list[list[str]] = []
    px = 2800.0
    t0 = 1_700_000_000_000
    for i in range(n):
        if 40 <= i < 52:
            drift = -8.0  # crash
        else:
            drift = -0.2 + (i % 3 - 1) * 0.4
        o = px
        h = max(o, o + drift) + 2.0
        l = min(o, o + drift) - 2.0
        c = px + drift
        rows.append([str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"])
        px = c
    return rows


def main() -> None:
    rows = _crash_then_flat(90)
    # after crash+flat tip must not arm absurd |slope|
    tip = _tip_provisional(rows, len(rows) - 1, use_15m=False)
    if tip.kind.is_channel:
        assert abs(tip.slope_low) <= MAX_CHANNEL_SLOPE + 1e-6, tip.slope_low

    d = discover(rows, allow_soft=True)
    if d.kind.is_channel:
        assert abs(d.slope_low) <= MAX_CHANNEL_SLOPE + 1e-6, (d.kind, d.slope_low, d.note)

    # force a steep living channel then walk into flat prices → must break
    steep = StructureState(
        kind=StructureKind.CHANNEL_DOWN,
        start_i=40,
        detect_i=50,
        anchor_i=50,
        slope_low=-2.5,
        slope_high=-2.5,
        init_low=2700.0,
        init_high=2720.0,
        pred_low=2700.0,
        pred_high=2720.0,
        structure_id="cd:steep:test",
        subkind="steep",
        use_15m_assist=False,
    )
    steep.refresh_pred_at(50)
    st = steep
    broke = False
    for i in range(55, len(rows)):
        st = update_structure(st, rows[: i + 1], break_confirm_bars=0)
        if "runaway" in (st.note or "") or st.structure_id != "cd:steep:test":
            broke = True
            break
        if st.kind.is_channel:
            assert abs(st.slope_low) <= MAX_CHANNEL_SLOPE + 1e-6, st.slope_low
    assert broke, (st.kind, st.note, st.pred_low, st.pred_high)
    print("no_flying_steep smoke ok", d.kind.value, getattr(d, "slope_low", None), "→", st.kind.value)


if __name__ == "__main__":
    main()
