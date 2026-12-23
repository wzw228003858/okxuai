"""Smoke: dense box expands to wrap candles, or ends when too wide."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure import StructureKind, StructureState
from okxuai.structure_detect import update_structure


def _row(i: int, o: float, h: float, l: float, c: float) -> list[str]:
    t0 = 1_700_000_000_000
    return [str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"]


def main() -> None:
    # build a tight box then a mild excursion that should expand
    rows: list[list[str]] = []
    for i in range(40):
        rows.append(_row(i, 4500, 4505, 4495, 4500 + (i % 3 - 1)))
    st = StructureState(
        kind=StructureKind.DENSE_TIGHT,
        start_i=20,
        detect_i=30,
        pred_low=4495.0,
        pred_high=4505.0,
        pred_mid=4500.0,
        structure_id="xt:test",
        subkind="tight",
        use_15m_assist=False,
    )
    # bar that pierces high by 6 pts → expand (still dense) OR promote to channel if grind
    rows.append(_row(40, 4504, 4511, 4502, 4509))
    st2 = update_structure(st, rows, break_confirm_bars=0)
    assert st2.kind.is_tradable, st2.kind
    if st2.kind.is_dense:
        assert st2.pred_high >= 4510.5, (st2.pred_high, st2.note)
        assert "dense_expand" in (st2.note or "") or st2.pred_high > 4505
    else:
        # diagonal promotion is acceptable — still must cover the pierce
        assert st2.kind.is_channel and float(st2.pred_high) >= 4509.0, (st2.kind, st2.pred_high, st2.note)

    # huge breakout → must NOT silently keep same box with gap; overflow/far → rediscover
    sid2 = st2.structure_id
    rows.append(_row(41, 4520, 4560, 4515, 4555))
    st3 = update_structure(st2, rows, break_confirm_bars=0)
    note3 = st3.note or ""
    ended = (
        "dense_overflow" in note3
        or "dense_far" in note3
        or "after_dense_overflow" in note3
        or st3.structure_id != sid2
        or (st2.kind.is_dense and st3.kind.is_channel)
    )
    assert ended, (note3, st3.structure_id, sid2, st3.pred_low, st3.pred_high)
    # must still be tradable (no empty)
    assert st3.kind.is_tradable, st3.kind
    print(
        "dense_wrap_or_end smoke ok",
        st2.kind.value,
        st2.pred_low,
        st2.pred_high,
        "→",
        st3.kind.value,
        st3.pred_low,
        st3.pred_high,
        note3[-80:],
    )


if __name__ == "__main__":
    main()
