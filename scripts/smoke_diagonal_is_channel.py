"""Smoke: diagonal climb must be 通道↑, not horizontal 窗体·宽."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import discover, _tip_provisional, update_structure
from okxuai.structure import StructureKind, StructureState


def _diagonal_up(n: int = 48) -> list[list[str]]:
    """Grind up ~0.40pt/bar — clear 通道↑, not horizontal 窗体."""
    rows: list[list[str]] = []
    t0 = 1_700_000_000_000
    base = 4500.0
    for i in range(n):
        mid = base + i * 0.40
        o = mid - 0.5
        c = mid + 0.5
        h = max(o, c) + 2.5
        l = min(o, c) - 2.5
        rows.append([str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"])
    return rows


def main() -> None:
    rows = _diagonal_up(50)
    tip = _tip_provisional(rows, len(rows) - 1, use_15m=False)
    assert tip.kind.is_channel, (tip.kind, tip.note, tip.slope_low)
    assert tip.kind == StructureKind.CHANNEL_UP, tip.kind
    assert float(tip.slope_low) > 0.05, tip.slope_low

    d = discover(rows, allow_soft=True)
    assert d.kind.is_channel, (d.kind, d.note)
    assert d.kind == StructureKind.CHANNEL_UP, d.kind

    # living: start as wide dense, must promote to channel on grind
    st = StructureState(
        kind=StructureKind.DENSE_WIDE,
        start_i=len(rows) - 20,
        detect_i=len(rows) - 10,
        pred_low=min(float(r[3]) for r in rows[-20:]),
        pred_high=max(float(r[2]) for r in rows[-20:]),
        pred_mid=0.0,
        structure_id="xt:dense_test",
        subkind="wide",
        use_15m_assist=False,
        note="soft_dense",
    )
    st.pred_mid = round((st.pred_low + st.pred_high) / 2, 1)
    st2 = update_structure(st, rows, break_confirm_bars=0)
    assert st2.kind.is_channel, (st2.kind, st2.note)
    print("diagonal_is_channel smoke ok", tip.kind.value, f"slope={tip.slope_low:.3f}", tip.note[:70])


if __name__ == "__main__":
    main()
