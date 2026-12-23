"""Smoke: dense box must touch both upper and lower rails."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import (
    _dense_both_edges_ok,
    _soft_dense,
    _tip_provisional,
)


def _row(i: int, o: float, h: float, l: float, c: float) -> list[str]:
    t0 = 1_700_000_000_000
    return [str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"]


def main() -> None:
    # true range: bounce top and bottom
    rows = []
    for i in range(40):
        if i % 4 < 2:
            rows.append(_row(i, 4502, 4508, 4498, 4505))  # tag high
        else:
            rows.append(_row(i, 4498, 4502, 4492, 4495))  # tag low
    ok, why = _dense_both_edges_ok(rows, 20, 39, 4492.0, 4508.0, min_each=2)
    assert ok, why
    soft = _soft_dense(rows, 39, use_15m=False, lookback=14, tip_mode=True)
    assert soft is not None and soft.kind.is_dense, soft

    # one-sided: only ride the top, artificial floor never tagged
    rows2 = []
    for i in range(40):
        rows2.append(_row(i, 4504, 4508, 4501, 4505))  # all near top of 4490-4508
    # pretend box is wide with floor 4490 that never touches
    ok2, why2 = _dense_both_edges_ok(rows2, 20, 39, 4490.0, 4508.0, min_each=2)
    assert not ok2, why2

    # grind up — tip should prefer channel / not fake floating dense
    rows3 = []
    for i in range(50):
        mid = 4500 + i * 0.4
        rows3.append(_row(i, mid, mid + 2.5, mid - 2.5, mid + 0.5))
    tip = _tip_provisional(rows3, len(rows3) - 1, use_15m=False)
    assert tip.kind.is_tradable, tip.kind
    if tip.kind.is_dense:
        ok3, why3 = _dense_both_edges_ok(
            rows3, tip.start_i, len(rows3) - 1, tip.pred_low, tip.pred_high, min_each=1
        )
        assert ok3, (tip.note, why3)
    print("dense_both_edges smoke ok", soft.kind.value, tip.kind.value, why2)


if __name__ == "__main__":
    main()
