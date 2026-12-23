"""Smoke (legacy name): holes stay blank — no invented holefill quilt."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import finalize_chart_segments


def _row(i: int, px: float) -> list[str]:
    t0 = 1_700_000_000_000
    return [
        str(t0 + i * 3600_000),
        str(px),
        str(px + 3),
        str(px - 3),
        str(px),
        "0",
        "0",
        "0",
        "1",
    ]


def main() -> None:
    rows = [_row(i, 4500 + (i % 5)) for i in range(100)]
    # touch both edges in first segment window
    for i in range(60, 71):
        rows[i][2] = "4508"
        rows[i][3] = "4495"
        if i % 2 == 0:
            rows[i][2] = "4508"
        else:
            rows[i][3] = "4495"
    segs = [
        {
            "kind": "dense_tight",
            "label": "窗体·紧",
            "low": 4495.0,
            "high": 4508.0,
            "mid": 4501.5,
            "time_start": int(rows[60][0]) // 1000,
            "time_end": int(rows[70][0]) // 1000,
            "tradable": True,
            "structure_id": "a",
            "rail_start": [4495.0, 4508.0],
            "rail_end": [4495.0, 4508.0],
        },
        {
            "kind": "channel_up",
            "label": "通道↑·缓",
            "low": 4490.0,
            "high": 4510.0,
            "mid": 4500.0,
            "time_start": int(rows[85][0]) // 1000,
            "time_end": int(rows[99][0]) // 1000,
            "tradable": True,
            "structure_id": "b",
            "rail_start": [4488.0, 4502.0],
            "rail_end": [4495.0, 4512.0],
            "slope_low": 0.4,
            "slope_high": 0.4,
        },
    ]
    out, gaps = finalize_chart_segments(segs, rows, walk_start_i=60, min_bars=4)
    fills = [s for s in out if str(s.get("structure_id") or "").startswith("holefill")]
    assert not fills, fills
    # middle hole must remain as gap metadata, not a painted structure
    assert gaps, gaps
    dens = [s for s in out if str(s.get("kind") or "").startswith("dense")]
    for i, a in enumerate(dens):
        for b in dens[i + 1 :]:
            a0, a1 = int(a["time_start"]), int(a["time_end"])
            b0, b1 = int(b["time_start"]), int(b["time_end"])
            if b0 >= a0 and b1 <= a1:
                alo, ahi = float(a["low"]), float(a["high"])
                blo, bhi = float(b["low"]), float(b["high"])
                assert not (blo >= alo - 3 and bhi <= ahi + 3), (a, b)
    print("prefer_blank_holes smoke ok", len(out), "gaps", len(gaps), [s.get("kind") for s in out])


if __name__ == "__main__":
    main()
