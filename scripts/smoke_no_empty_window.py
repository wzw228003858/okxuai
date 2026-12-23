"""Smoke: every bar (after warmup) sits in dense or channel — no empty transition."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind, StructureState
from okxuai.structure_detect import coverage_stats, discover, update_structure, _tip_provisional


def _synthetic(n: int = 120) -> list[list[str]]:
    rows: list[list[str]] = []
    px = 2700.0
    t0 = 1_700_000_000_000
    for i in range(n):
        # mix range + mild drift so scanners sometimes miss → tip/force must fill
        drift = 0.4 if (i // 20) % 2 == 0 else -0.35
        o = px
        h = px + 3.5 + (i % 5) * 0.2
        l = px - 3.2 - (i % 4) * 0.15
        c = px + drift
        rows.append([str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"])
        px = c
    return rows


def main() -> None:
    rows = _synthetic(140)
    tip = _tip_provisional(rows, len(rows) - 1, use_15m=False)
    assert tip.kind.is_tradable, tip

    d = discover(rows, allow_soft=True)
    assert d.kind.is_tradable and d.kind != StructureKind.TRANSITION, d

    # allow_soft False may be empty for probe — soft path must not
    st = StructureState(kind=StructureKind.TRANSITION, use_15m_assist=False)
    empty = 0
    for i in range(40, len(rows)):
        st = update_structure(st, rows[: i + 1], break_confirm_bars=0)
        if not st.kind.is_tradable:
            empty += 1
    assert empty == 0, f"empty bars={empty} last={st.to_dict()}"

    stats = coverage_stats(rows, step=1, use_15m_assist=False)
    assert stats["transition_pct"] == 0.0, stats
    assert stats["tradable_pct"] == 1.0, stats
    print("no_empty_window smoke ok", json.dumps(stats.get("kinds"), ensure_ascii=False))


if __name__ == "__main__":
    main()
