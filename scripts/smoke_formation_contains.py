"""Smoke: formation envelope must contain the K-lines used to fit it."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.structure_detect import discover, _tip_provisional


def _synthetic(n: int = 100) -> list[list[str]]:
    rows: list[list[str]] = []
    px = 2700.0
    t0 = 1_700_000_000_000
    for i in range(n):
        drift = 0.55 if (i // 18) % 2 == 0 else -0.4
        o = px
        h = px + 4.0
        l = px - 3.5
        c = px + drift
        rows.append([str(t0 + i * 3600_000), str(o), str(h), str(l), str(c), "0", "0", "0", "1"])
        px = c
    return rows


def _inside(st, rows) -> tuple[int, int]:
    i0 = max(0, st.start_i)
    i1 = len(rows) - 1
    hit = 0
    tot = 0
    pad = max(st.width() * 0.05, 1.0)
    for j in range(i0, i1 + 1):
        tot += 1
        hi = float(rows[j][2])
        lo = float(rows[j][3])
        if st.kind.is_channel:
            blo, bhi = st.bounds_at(j)
        else:
            blo, bhi = st.pred_low, st.pred_high
        # candle overlaps envelope (not floating above/below)
        if lo <= bhi + pad and hi >= blo - pad:
            hit += 1
    return hit, tot


def main() -> None:
    rows = _synthetic(110)
    tip = _tip_provisional(rows, len(rows) - 1, use_15m=False)
    hit, tot = _inside(tip, rows)
    assert tot >= 6 and hit / tot >= 0.85, (tip.kind, tip.note, hit, tot, tip.pred_low, tip.pred_high)

    d = discover(rows, allow_soft=True)
    hit2, tot2 = _inside(d, rows)
    assert tot2 >= 6 and hit2 / tot2 >= 0.75, (d.kind, d.note, hit2, tot2)

    # geometry: rail at start != only tip flat over empty future
    assert d.start_i >= 0 and d.start_i < len(rows) - 1, d.start_i
    print("formation_contains_klines ok", d.kind.value, f"{hit2}/{tot2}", tip.note[:40])


if __name__ == "__main__":
    main()
