"""Smoke: sideways chop must be 窗体, not fake 通道↑·陡."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind
from okxuai.structure_detect import discover, _tip_provisional


def _sideways(n: int = 80) -> list[list[str]]:
    rows: list[list[str]] = []
    mid = 4500.0
    t0 = 1_700_000_000_000
    for i in range(n):
        # chop inside ~12pt box, almost no net drift
        wobble = ((i % 5) - 2) * 1.8
        o = mid + wobble
        h = o + 3.0
        l = o - 3.0
        c = mid + ((i % 7) - 3) * 0.6
        rows.append([str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"])
    return rows


def main() -> None:
    rows = _sideways(90)
    tip = _tip_provisional(rows, len(rows) - 1, use_15m=False)
    assert tip.kind.is_dense, (tip.kind, tip.note, tip.slope_low)

    d = discover(rows, allow_soft=True)
    assert d.kind.is_dense, (d.kind, d.note, getattr(d, "slope_low", None))
    assert not d.kind.is_channel
    print("sideways_is_box smoke ok", d.kind.value, d.note[:60])


if __name__ == "__main__":
    main()
