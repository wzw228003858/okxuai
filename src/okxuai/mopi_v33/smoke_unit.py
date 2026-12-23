"""Small synthetic checks for mopi v3.3 building blocks."""
from __future__ import annotations

from okxuai.mopi_v33.atr import grade_atr_pct
from okxuai.mopi_v33.ladders import build_ladders, trend_allowed_sides
from okxuai.mopi_v33.params import load_params
from okxuai.mopi_v33.swings import SwingAnchor, bias_from_swings, resonance_mult
from okxuai.box_v2 import Swing


def test_grade_and_trend() -> None:
    from dataclasses import replace

    p = load_params()
    assert grade_atr_pct("BTC-USDT-SWAP", 0.9, p) == "low"
    assert grade_atr_pct("BTC-USDT-SWAP", 1.2, p) == "mid"
    assert grade_atr_pct("BTC-USDT-SWAP", 2.0, p) == "high"
    # counter (default): fade
    assert trend_allowed_sides(0.06, p) == {"short"}
    assert trend_allowed_sides(-0.06, p) == {"long"}
    assert trend_allowed_sides(0.01, p) == {"short", "long"}
    # follow: with-trend
    pf = replace(p, trend_filter_mode="follow")
    assert trend_allowed_sides(0.06, pf) == {"long"}
    assert trend_allowed_sides(-0.06, pf) == {"short"}
    assert trend_allowed_sides(0.01, pf) == {"short", "long"}


def test_resonance_and_ladder_counts() -> None:
    p = load_params()
    assert resonance_mult("short", "short", p) == 1.2
    assert resonance_mult("short", "long", p) == 1.0
    anchor = SwingAnchor(
        near_resist=110.0,
        near_support=90.0,
        far_resist=110.0 + 1.5 * 2.0,
        far_support=90.0 - 1.5 * 2.0,
        bias="short",
    )
    low = build_ladders(
        inst_id="BTC-USDT-SWAP",
        px=100.0,
        atr=2.0,
        grade="low",
        anchor=anchor,
        bias_1h="short",
        equity=500.0,
        ret_24h=0.0,
        params=p,
    )
    # both sides: 6 short + 6 long
    assert len(low) == 12
    mid = build_ladders(
        inst_id="BTC-USDT-SWAP",
        px=100.0,
        atr=2.0,
        grade="mid",
        anchor=anchor,
        bias_1h="flat",
        equity=500.0,
        ret_24h=0.0,
        params=p,
    )
    assert len(mid) == 6
    high = build_ladders(
        inst_id="BTC-USDT-SWAP",
        px=100.0,
        atr=2.0,
        grade="high",
        anchor=anchor,
        bias_1h="flat",
        equity=500.0,
        ret_24h=0.06,
        params=p,
    )
    # trend filter: only shorts
    assert len(high) == 1
    assert high[0].side == "short"


def test_bias() -> None:
    sw = [
        Swing(i=10, kind="H", price=105.0),
        Swing(i=12, kind="L", price=80.0),
    ]
    assert bias_from_swings(sw, 100.0) == "short"


def test_far_second_swing() -> None:
    from okxuai.box_v2 import Swing
    from okxuai.mopi_v33.swings import second_far_level

    # beyond 0.6*ATR=1.2 → 102, 105, 110 → take first = 102 (ref: next after near)
    sw = [
        Swing(i=1, kind="H", price=100.5),  # too close (<0.6ATR)
        Swing(i=2, kind="H", price=102.0),
        Swing(i=3, kind="H", price=105.0),
        Swing(i=4, kind="H", price=110.0),
    ]
    far = second_far_level(
        sw,
        kind="H",
        near=100.0,
        atr=2.0,
        min_sep_atr=0.6,
        fallback_atr=1.5,
        side_sign=1,
    )
    assert abs(far - 102.0) < 1e-9, far
    # none beyond sep → fallback 100+1.5*2=103
    sw2 = [Swing(i=1, kind="H", price=100.5)]
    far2 = second_far_level(
        sw2,
        kind="H",
        near=100.0,
        atr=2.0,
        min_sep_atr=0.6,
        fallback_atr=1.5,
        side_sign=1,
    )
    assert abs(far2 - 103.0) < 1e-9, far2


if __name__ == "__main__":
    test_grade_and_trend()
    test_resonance_and_ladder_counts()
    test_bias()
    test_far_second_swing()
    print("ok")
