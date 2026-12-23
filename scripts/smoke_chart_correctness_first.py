"""Smoke: chart finalize prefers blank gaps over fake holefill/covfill patches."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import finalize_chart_segments, collect_time_gaps


def _row(i: int, px: float, *, hi: float | None = None, lo: float | None = None) -> list[str]:
    t0 = 1_700_000_000_000
    h = px + 3 if hi is None else hi
    l = px - 3 if lo is None else lo
    return [
        str(t0 + i * 3600_000),
        str(px),
        str(h),
        str(l),
        str(px),
        "0",
        "0",
        "0",
        "1",
    ]


def main() -> None:
    # sideways range with clear both-edge touches
    rows: list[list[str]] = []
    for i in range(100):
        if i < 70:
            px = 4500.0 + (i % 3) * 0.2
            rows.append(_row(i, px, hi=4508.0 if i % 7 == 0 else px + 2, lo=4495.0 if i % 11 == 0 else px - 2))
        else:
            # diagonal grind — should NOT become a dense patch via finalize
            px = 4500.0 + (i - 70) * 1.2
            rows.append(_row(i, px, hi=px + 4, lo=px - 2))

    segs = [
        {
            "kind": "dense_mid",
            "label": "窗体·中",
            "low": 4495.0,
            "high": 4508.0,
            "mid": 4501.5,
            "time_start": int(rows[60][0]) // 1000,
            "time_end": int(rows[69][0]) // 1000,
            "tradable": True,
            "structure_id": "real:dense",
            "rail_start": [4495.0, 4508.0],
            "rail_end": [4495.0, 4508.0],
        },
        {
            "kind": "dense_mid",
            "label": "假补丁",
            "low": 4490.0,
            "high": 4520.0,
            "mid": 4505.0,
            "time_start": int(rows[72][0]) // 1000,
            "time_end": int(rows[80][0]) // 1000,
            "tradable": True,
            "structure_id": "holefill:72:80:dense_mid",
        },
        {
            "kind": "dense_tight",
            "label": "短碎片",
            "low": 4510.0,
            "high": 4516.0,
            "mid": 4513.0,
            "time_start": int(rows[90][0]) // 1000,
            "time_end": int(rows[91][0]) // 1000,
            "tradable": True,
            "structure_id": "frag:short",
            "rail_start": [4510.0, 4516.0],
            "rail_end": [4510.0, 4516.0],
        },
        {
            "kind": "dense_wide",
            "label": "斜磨伪窗体",
            "low": 4498.0,
            "high": 4535.0,
            "mid": 4516.5,
            "time_start": int(rows[70][0]) // 1000,
            "time_end": int(rows[95][0]) // 1000,
            "tradable": True,
            "structure_id": "grind:fake",
            "rail_start": [4498.0, 4535.0],
            "rail_end": [4498.0, 4535.0],
        },
    ]

    out, gaps = finalize_chart_segments(segs, rows, walk_start_i=60, min_bars=4)
    fake = [
        s
        for s in out
        if any(str(s.get("structure_id") or "").startswith(p) for p in ("holefill:", "covfill:", "edgefix:"))
    ]
    assert not fake, fake
    assert all(str(s.get("structure_id") or "") != "frag:short" for s in out), out
    assert all(str(s.get("structure_id") or "") != "grind:fake" for s in out), out
    assert any(str(s.get("structure_id") or "") == "real:dense" for s in out), out
    assert gaps, "expected uncovered gaps after dropping fake fills"
    # collect_time_gaps standalone should also see holes
    g2 = collect_time_gaps(out, rows, walk_start_i=60)
    assert g2, g2
    print(
        "chart_correctness_first ok",
        "segs",
        len(out),
        "gaps",
        len(gaps),
        [s.get("structure_id") for s in out],
    )


if __name__ == "__main__":
    main()
