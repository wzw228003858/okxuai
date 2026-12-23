"""Smoke: dense chart segments must contain K-lines (or become channel)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind, StructureState
from okxuai.structure_detect import contain_or_split_dense, update_structure


def _row(i: int, o: float, h: float, l: float, c: float) -> list[str]:
    t0 = 1_700_000_000_000
    return [str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"]


def main() -> None:
    rows: list[list[str]] = []
    for i in range(40):
        rows.append(_row(i, 4500, 4506, 4494, 4500))
    # spike on bar 40 that chart step might skip conceptually
    rows.append(_row(40, 4505, 4535, 4500, 4530))
    rows.append(_row(41, 4530, 4532, 4525, 4528))
    st = StructureState(
        kind=StructureKind.DENSE_TIGHT,
        start_i=20,
        detect_i=30,
        pred_low=4494.0,
        pred_high=4506.0,
        pred_mid=4500.0,
        structure_id="xt:t",
        subkind="tight",
        use_15m_assist=False,
        note="soft_dense",
    )
    # simulate step jump to i=41 without updating on 40
    st2 = contain_or_split_dense(st, rows, 41)
    assert st2.kind.is_tradable, st2.kind
    if st2.kind.is_dense:
        # must wrap the spike
        assert st2.pred_high >= 4534.5, (st2.pred_high, st2.note)
        assert st2.pred_low <= 4494.5, st2.pred_low
    else:
        assert st2.kind.is_channel, st2.kind
    print("segment_contains smoke ok", st2.kind.value, st2.pred_low, st2.pred_high, (st2.note or "")[-60:])


if __name__ == "__main__":
    main()
