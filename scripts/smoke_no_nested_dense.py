"""Smoke: no dense box nested inside another dense box."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import suppress_outer_segments


def main() -> None:
    segs = [
        {
            "kind": "dense_mid",
            "label": "窗体·中",
            "low": 4000.0,
            "high": 4300.0,
            "time_start": 1000,
            "time_end": 5000,
            "tradable": True,
            "structure_id": "holefill:outer",
        },
        {
            "kind": "dense_mid",
            "label": "窗体·中",
            "low": 4200.0,
            "high": 4280.0,
            "time_start": 4000,
            "time_end": 5000,
            "tradable": True,
            "structure_id": "inner",
        },
        {
            "kind": "channel_up",
            "label": "通道↑·缓",
            "low": 4100.0,
            "high": 4180.0,
            "time_start": 2000,
            "time_end": 3000,
            "tradable": True,
            "structure_id": "ch",
        },
    ]
    out = suppress_outer_segments(segs)
    ids = [s["structure_id"] for s in out]
    assert "holefill:outer" not in ids, ids
    assert "inner" in ids and "ch" in ids, ids
    print("no_nested_dense smoke ok", ids)


if __name__ == "__main__":
    main()
