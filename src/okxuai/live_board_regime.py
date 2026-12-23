#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Causal BJ-day MA regime helpers for live board ls3f (BTC/ETH via trend_inst)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

BJ = timezone(timedelta(hours=8))


def bj_day_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=BJ).strftime("%Y-%m-%d")


def build_bj_daily_closes(
    rows: Iterable[tuple[int, float]],
) -> list[tuple[str, float]]:
    """rows: (ts_ms, close). Last close per BJ day."""
    best: dict[str, tuple[int, float]] = {}
    for ts, c in rows:
        try:
            tsi = int(ts)
            cf = float(c)
        except Exception:
            continue
        if cf <= 0:
            continue
        d = bj_day_str(tsi)
        prev = best.get(d)
        if prev is None or tsi > prev[0]:
            best[d] = (tsi, cf)
    return [(d, best[d][1]) for d in sorted(best.keys())]


def btc_prior_day_ret(
    closes: list[tuple[str, float]], asof_day: str
) -> float | None:
    """Prior complete BJ-day close/close (days strictly before asof_day).

    Same causal rule as BT ``simulate_6slot.btc_prior_day_ret``.
    """
    xs = [c for d, c in closes if d < asof_day]
    if len(xs) < 2:
        return None
    a, b = float(xs[-2]), float(xs[-1])
    if a <= 0 or b <= 0:
        return None
    return b / a - 1.0


def day_flow_side_jobs(
    mode: str,
    *,
    btc_ret: float | None,
    thr: float = 0.0,
    max_slots: int = 8,
) -> list[tuple[str, int]]:
    """Map day_flow_mode + prior BTC day ret → (side, cap) jobs.

    flip_long_up: BTC prior day > thr → all long (gainers); else all short (losers).
    hedge_day_open*: live resolves via LiveBoardCrushTrader._day_flow_jobs (sticky).
    """
    m = str(mode or "off").strip().lower()
    n = max(1, int(max_slots))
    t = max(0.0, float(thr or 0.0))
    if m in {"", "off", "0", "false", "none"}:
        return []
    if m == "flip_long_up":
        if btc_ret is not None and float(btc_ret) > t:
            return [("long", n)]
        return [("short", n)]
    if m == "block_short_up":
        if btc_ret is not None and float(btc_ret) > t:
            return []
        return [("short", n)]
    # hedge_day_open handled by live trader (needs sticky + day-open majors)
    if m in {"hedge_day_open", "hedge_day_open_prior"}:
        return []
    # Unknown modes: no override (caller keeps default short-only)
    return []


def majors_thr_long(
    btc_ret: float | None,
    eth_ret: float | None,
    thr: float,
    *,
    sol_ret: float | None = None,
    majors_ref: str | None = None,  # ignored; always both (≥2/3)
) -> bool:
    """True if ≥2 of {BTC,ETH,SOL} confirm long past +thr.

    ``majors_ref`` is accepted but ignored (avg/btc removed; only both).
    """
    del majors_ref  # API compat for old call sites
    t = float(thr or 0)
    if t <= 0:
        return False
    oks = [
        float(r) >= t - 1e-15
        for r in (btc_ret, eth_ret, sol_ret)
        if r is not None
    ]
    return sum(1 for o in oks if o) >= 2


def majors_thr_short(
    btc_ret: float | None,
    eth_ret: float | None,
    thr: float,
    *,
    sol_ret: float | None = None,
    majors_ref: str | None = None,  # ignored; always both (≥2/3)
) -> bool:
    """True if ≥2 of {BTC,ETH,SOL} confirm short past −thr.

    ``majors_ref`` is accepted but ignored (avg/btc removed; only both).
    """
    del majors_ref
    t = float(thr or 0)
    if t <= 0:
        return False
    oks = [
        float(r) <= -t + 1e-15
        for r in (btc_ret, eth_ret, sol_ret)
        if r is not None
    ]
    return sum(1 for o in oks if o) >= 2


def majors_composite_ret(
    btc_ret: float | None,
    eth_ret: float | None,
    *,
    sol_ret: float | None = None,
    majors_ref: str | None = None,  # ignored; always mean of available
) -> float | None:
    """Single float for divx / day-ret display: mean of available BTC/ETH/SOL."""
    del majors_ref
    xs = [float(x) for x in (btc_ret, eth_ret, sol_ret) if x is not None]
    if not xs:
        return None
    return sum(xs) / len(xs)


def trend_regime_at(
    closes: list[tuple[str, float]],
    asof_day: str,
    *,
    ma_fast: int = 50,
    ma_slow: int = 200,
    rule: str = "stack",
) -> str:
    """Only days strictly before asof_day (causal)."""
    mf = max(2, int(ma_fast))
    ms = max(mf + 1, int(ma_slow))
    xs = [c for d, c in closes if d < asof_day]
    if len(xs) < ms:
        return "range"
    c = xs[-1]
    f = sum(xs[-mf:]) / float(mf)
    s = sum(xs[-ms:]) / float(ms)
    mode = str(rule or "stack").strip().lower()
    if mode in {"above200", "ma200", "price_ma200"}:
        return "bull" if c > s else "bear"
    if mode in {"ma50_200", "ma_cross", "cross"}:
        if f > s:
            return "bull"
        if f < s:
            return "bear"
        return "range"
    if c > f and f > s:
        return "bull"
    if c < f and f < s:
        return "bear"
    return "range"


def dir_side_jobs(
    regime: str,
    *,
    bull_mode: str = "long",
    max_slots: int = 8,
) -> list[tuple[str, int]]:
    """Return list of (side, side_slot_cap).

    bull_mode=block: short-only strategy that idles in bull (no longs in range).
    """
    half = max(1, int(max_slots) // 2)
    half = max(1, min(int(max_slots), half))
    bm = str(bull_mode or "long").strip().lower()
    if regime == "bull":
        if bm == "block":
            return []
        if bm == "short":
            return [("short", int(max_slots))]
        if bm == "mix":
            return [("short", half), ("long", half)]
        if bm == "half":
            return [("long", half)]
        return [("long", int(max_slots))]
    if regime == "bear":
        return [("short", int(max_slots))]
    # range: block = keep short-only (涨停开空 only pauses bull; never flip long)
    if bm == "block":
        return [("short", int(max_slots))]
    return [("short", half), ("long", half)]


def raw_board_top_n(
    rets: dict[str, float],
    *,
    top_n: int = 3,
    long_board: bool = False,
) -> list[str]:
    if not rets:
        return []
    need = max(1, int(top_n))
    ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
    return [i for i, _ in ordered[:need]]


def passes_board_displace(
    inst: str,
    *,
    now_top: list[str],
    now_rets: dict[str, float],
    prev_top: list[str],
    prev_rets: dict[str, float],
    long_board: bool = False,
) -> bool:
    """Reject TopN entrants that only filled vacancies left by leavers.

    Short: leavers rose (open24 up) → 补位币若非自身更砸 / 不够惨，视为假上榜.
    Long: leavers fell → symmetric.
    """
    if not prev_top or inst not in now_top:
        return True
    if inst in prev_top:
        return True  # stayed on board
    leavers_prev: list[float] = []
    for p in prev_top:
        if p in now_top:
            continue
        pr = prev_rets.get(p)
        nr = now_rets.get(p)
        if pr is None or nr is None:
            continue
        if long_board:
            if float(nr) < float(pr):
                leavers_prev.append(float(pr))
        else:
            if float(nr) > float(pr):  # left losers by rising
                leavers_prev.append(float(pr))
    if not leavers_prev:
        return True
    cand_now = now_rets.get(inst)
    if cand_now is None:
        return False
    cand_prev = prev_rets.get(inst)
    if long_board:
        if cand_prev is not None and float(cand_now) > float(cand_prev):
            return True
        return float(cand_now) >= max(leavers_prev)
    if cand_prev is not None and float(cand_now) < float(cand_prev):
        return True  # own open24 worsened
    return float(cand_now) <= min(leavers_prev)
