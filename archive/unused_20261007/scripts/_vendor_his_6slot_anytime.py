#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Continuous board monitor: enter when Top3→gate, max 6 slots, live TP/SL.

NO look-ahead (open24). No BJ00/01 restriction — every 1H:
  enter if on board + free slot among 6
  exit: price TP 3% / SL 10%, or max-hold 24h
  size: margin = eq*0.95 / 6 (per new fill, free-capped)
  cool+shadow on entry skips

Compare vs live BJ00/01 samehour + TP3%/SL10% (N_WIN=2).
Also random 12×1y on the 6-slot continuous variant.
"""
from __future__ import annotations

import csv
import json
import math
import random
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
import retest_live_tp_mae_study as tpmod  # noqa: E402
from bt_funding import FundingBook  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_anytime.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_anytime.txt"

MAX_SLOTS = 6
TP = 0.03
SL = 0.10
MAX_HOLD_H = 24
SLIP = 0.0015  # ~15bp/side extra vs mid (thin loser book); FEE is taker
ENTRY_SLIP = 0.0008  # adverse short entry; scaled up on thin 24h vol
VOL_NOTIONAL_FRAC = 0.0002  # cap notional at 0.02% of causal 24h quote vol
HEDGE_MAX_LEVER = 20.0
BOARD_ROTATE_AFTER_TP = False  # live: after TP wait 30s, same hour / same inst can refill
MIN_MARGIN = 5.0
POLL_MS = 30_000  # live poll_sec=30; 1m last cached per (inst, hour) not 250×1m every poll
DAILY_CSV_COLS = (
    ("day", "日期"),
    ("eq", "已实现权益"),
    ("mtm", "市值权益"),
    ("day_pnl", "当日盈亏"),
    ("day_ret_pct", "当日收益率%"),
    ("dd", "累计最大回撤%"),
    ("peak", "权益峰值"),
    ("min_mtm", "当日最低市值"),
    ("n_enter", "当日开仓"),
    ("n_tp", "当日止盈"),
    ("n_sl", "当日止损"),
    ("n_maxhold", "当日超时平"),
    ("n_open", "日终持仓"),
    ("n_exit", "当日平仓"),
    ("topup", "当日补金"),
    ("topup_cum", "累计补金"),
)
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS

# BTC daily MA regime actions for new entries (holds unchanged).
# long = during that regime, enter 涨幅榜 longs instead of crush shorts.
TREND_ACTS = ("full", "half", "block", "long")
TREND_HALF_MULT = 0.5


def _bj_day_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(int(ts_ms) / 1000.0, bt.BJ).strftime("%Y-%m-%d")


def build_bj_daily_closes(m: dict) -> list[tuple[str, float]]:
    """BJ-calendar daily close from 1H map: last bar close per BJ day."""
    best: dict[str, tuple[int, float]] = {}
    for ts, row in (m or {}).items():
        try:
            c = float(row[4])
        except Exception:
            continue
        if c <= 0:
            continue
        d = _bj_day_str(int(ts))
        tsi = int(ts)
        prev = best.get(d)
        if prev is None or tsi > prev[0]:
            best[d] = (tsi, c)
    return [(d, best[d][1]) for d in sorted(best.keys())]


def trend_regime_at(
    closes: list[tuple[str, float]],
    asof_day: str,
    *,
    ma_fast: int = 50,
    ma_slow: int = 200,
    rule: str = "stack",
) -> str:
    """Causal regime using only BJ days strictly before asof_day.

    rule:
      stack (default): bull close>MA_fast>MA_slow; bear close<MA_fast<MA_slow; else range
      above200: bull close>MA_slow; bear close<MA_slow (no range once history enough)
      ma50_200: bull MA_fast>MA_slow; bear MA_fast<MA_slow (ignore price; no range)
    """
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
    # stack
    if c > f and f > s:
        return "bull"
    if c < f and f < s:
        return "bear"
    return "range"


def combine_trend_regimes(a: str, b: str, *, mode: str) -> str:
    """Combine BTC/ETH (or any two) regimes.

    mode:
      and — same regime only; else range (both agree)
      or  — agree → that; one extreme + range → extreme; bull vs bear → range
    """
    aa = str(a or "range")
    bb = str(b or "range")
    m = str(mode or "and").strip().lower()
    if aa == bb:
        return aa
    if m in {"or", "any"}:
        if aa == "range":
            return bb
        if bb == "range":
            return aa
        return "range"  # bull vs bear
    return "range"  # and / both


def _norm_trend_act(v: str | None) -> str:
    a = str(v or "full").strip().lower()
    return a if a in TREND_ACTS else "full"


@dataclass
class Leg6:
    inst: str
    entry_ts: int
    o: float
    margin: float
    rank_ret: float
    side: str = "short"  # short | long
    lever: float = 5.0  # per-leg leverage (for dynamic regime switching)
    max_hold_h: int = 18  # per-leg max hold hours (for dynamic regime switching)


def _leg_px_ret(leg: Leg6, px: float) -> float:
    """Signed PnL ret vs entry (positive = profit) for short or long."""
    if leg.o <= 0 or px <= 0:
        return 0.0
    if str(getattr(leg, "side", "short") or "short").lower() == "long":
        return (px - leg.o) / leg.o
    return (leg.o - px) / leg.o


def simulate_6slot(
    maps: dict,
    stamps: list[int],
    deny: set[str],
    *,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
    cool: bool = True,
    t0: int | None = None,
    t1: int | None = None,
    max_slots: int = MAX_SLOTS,
    tp: float = TP,
    sl: float = SL,
    max_hold_h: int = MAX_HOLD_H,
    # Dynamic per-entry leverage / max-hold callbacks (for ADX regime switching etc).
    # Return None → fall back to global lever / max_hold_h. Receives ts_ms.
    lever_cb: object = None,  # callable(ts_ms) -> float | None
    max_hold_cb: object = None,  # callable(ts_ms) -> int | None
    # If True, reset all per-instance cool-downs and streak counters at every BJ midnight.
    # Imitates "daily fresh start" — SL cool, consec SL streak+cool, tp burst cool, tp reentry block.
    # Does NOT flatten open positions (those continue across days).
    daily_reset_cool: bool = False,
    sl_cool_h: float = 0.0,
    tp_reentry: str = "immediate",
    tp_cool_h: float = 0.0,
    # Rolling TP burst: if >=cap TPs within win_sec, block NEW entries until last_tp+cool_sec.
    # 0 cap = off. Holds keep TP/SL/maxhold.
    tp_burst_cap: int = 0,
    tp_burst_win_sec: float = 0.0,
    tp_burst_cool_sec: float = 0.0,
    entry_window_sec: int = 0,
    # Block NEW entries in the first N seconds of each hour (0=off).
    # e.g. 600 = :00–:10 停开 (整点后前10分钟).
    entry_block_first_sec: int = 0,
    # Block NEW entries in the last N seconds of each hour (0=off).
    # e.g. 600 = :50–:59 停开 (下一整点前10分钟).
    entry_block_last_sec: int = 0,
    near_tp_frac: float = 0.0,
    near_tp_wait_sec: int = 0,
    daily_path: str | Path | None = None,
    intrabar=None,
    funding: FundingBook | None = None,
    topup_floor: float = 0.0,
    keep_trades: bool = False,
    # Skip new entries when majors' open24 ret exceeds threshold (0=off).
    # mode: both=BTC&ETH, btc=BTC only, eth=ETH only, either=BTC|ETH
    skip_major_up: float = 0.0,
    skip_major_mode: str = "both",
    # Rolling-24h SL controls (0=off):
    # - burst_sl_cap: if >0, record SL hits; entry blocked while count>=cap (gate)
    # - burst_sl_cool_h: if >0, also start a timed cool when count first reaches cap
    burst_sl_cap: int = 0,
    burst_sl_cool_h: float = 0.0,
    # Consecutive SL without TP between (0=off): streak>=cap -> no entries for cool_h
    consec_sl_cap: int = 0,
    consec_sl_cool_h: float = 0.0,
    # True: on consec trigger also flatten all remaining open legs (not only stop entries)
    consec_sl_flat: bool = False,
    # Daily loss melt: mtm down >= frac from BJ day-start -> no new entries until next BJ 0:00
    daily_loss_frac: float = 0.0,
    # True: melted until BJ 0:00; False: resume same day when mtm recovers above melt line
    daily_loss_cross_day: bool = True,
    # On melt trigger: block=new entries only; half_flat=close worst half then block; full_flat=flat all
    daily_loss_on_trigger: str = "block",
    # BJ calendar day: stop new entries after this many SL exits (0=off); resets at 0:00
    daily_sl_cap: int = 0,
    # Soft: after this many BJ-day SL exits, new-entry margin *= mult (0=off); holds unchanged
    daily_sl_soft_cap: int = 0,
    daily_sl_soft_mult: float = 0.5,
    # Skip entry if (entry_px - low24)/low24 > threshold (0=off). low24=min 1H low over prior 24h.
    max_bounce_from_low24: float = 0.0,
    # BTC (or trend_inst) BJ daily MA50/200 regime → new-entry action (full|half|block).
    # All "full" = off. Regime uses prior complete BJ days only (no same-day lookahead).
    trend_bull: str = "full",
    trend_range: str = "full",
    trend_bear: str = "full",
    trend_inst: str = "BTC-USDT-SWAP",
    trend_ma_fast: int = 50,
    trend_ma_slow: int = 200,
    # stack | above200 | ma50_200 — see trend_regime_at
    trend_regime_rule: str = "stack",
    # Directional book: bull→long only, bear→short only, range→both (half slots each).
    # When True, ignores trend_bull/range/bear act strings for direction.
    trend_dir: bool = False,
    # Skip TopN new entrants that only appeared because leavers improved (short)
    # or worsened (long) — "假上榜" filter. Needs prior hour board (causal).
    board_displace_filter: bool = False,
    # Short board: raw open24 TopN must each be ≤ -min_abs_ret or skip all entries.
    require_top_n_all_abs: bool = False,
    # Range regime: per-side slot cap (0 = max_slots//2). Bull/bear still use full max_slots.
    trend_range_side_cap: int = 0,
    # On BJ-day regime change: flatten all open legs at first hour of new day.
    trend_flip_flat: bool = False,
    # Bull regime action when trend_dir: long | block | short | half | mix
    # half = long with max_slots//2; mix = short+long half each (range-like).
    trend_bull_mode: str = "long",
    # If >0: skip NEW longs when prior complete BJ-day BTC close/close ret <= -thr.
    btc_day_ret_stop_long: float = 0.0,
    # If True: btc_day_ret_stop_long only applies in bull regime (range longs still OK).
    btc_day_ret_stop_long_bull_only: bool = False,
    # If >0: after N consecutive completed BJ loss-days, block NEW entries today.
    loss_day_streak_cap: int = 0,
    # If True: when streak>=cap at day open, flatten residual open legs once.
    loss_day_streak_flat: bool = False,
    # If >0: when completed loss-streak >= this (but still < cap), cut new size by soft_mult.
    loss_day_soft_from: int = 0,
    # If True: when trend_dir opens long, pick 跌幅榜 (losers) instead of 涨幅榜.
    long_from_losers: bool = False,
    # If True: skip NEW shorts unless open24 worsened vs prior hour (仍在砸).
    short_still_worsening: bool = False,
    # Full book + frac legs underwater → flatten all, block until next BJ day (0=off).
    fullbook_loss_frac: float = 0.0,
    fullbook_loss_flat: bool = True,
    # Condition must hold this many hours (BT); 0 = immediate. Live uses hold_sec.
    fullbook_loss_hold_h: float = 1.0,
    # Rank lookback hours for open(ts)/open(ts-Nh); 24 = live open24h.
    board_rank_h: int = 24,
    # Peak-equity drawdown circuit: mtm <= peak*(1-frac) → block (0=off).
    peak_dd_frac: float = 0.0,
    # Flatten open legs once when first entering peak-dd state.
    peak_dd_flat: bool = True,
    # Dual trend: off | eth | and | or  (eth=只用ETH; and/or=BTC+ETH合约定势)
    trend_dual: str = "off",
    # Stop stamp loop when no open legs and mtm < MIN_EQ (live can't size new entries).
    stop_at_min_eq: bool = False,
    # Board refresh: "hour" = freeze open24 at hour open (default BT);
    # "1m" = mid-hour re-rank by last closed 1m close / close(t-24h) (needs px_1m).
    # Hour-open fills still use open24 so both modes match at :00.
    board_refresh: str = "hour",
    # inst -> {1m_ts_ms: close} covering [window-24h, window_end]; required for board_refresh=1m
    px_1m: dict[str, dict[int, float]] | None = None,
    # Mid-hour poll / post-TP refill wait (live poll_sec). Default 30.
    poll_sec: float = 30.0,
    # True: force-close leftover legs at window end (legacy). False: keep open;
    # equity_end / last-day flush use MTM (unrealized counted) — day-window reports.
    eod_flat: bool = True,
) -> dict:
    if t0 is not None:
        stamps = [t for t in stamps if t >= t0]
    if t1 is not None:
        stamps = [t for t in stamps if t < t1]
    if not stamps:
        return {}

    poll_ms = int(float(poll_sec or 0) * 1000)
    if poll_ms <= 0:
        poll_ms = int(POLL_MS)

    # Dynamic per-entry helpers
    _lever_cb = lever_cb if callable(lever_cb) else None
    _max_hold_cb = max_hold_cb if callable(max_hold_cb) else None

    def _cur_lever(ts: int) -> float:
        if _lever_cb:
            v = _lever_cb(int(ts))
            if v is not None:
                return float(v)
        return float(lever)

    def _cur_max_hold_h(ts: int) -> int:
        if _max_hold_cb:
            v = _max_hold_cb(int(ts))
            if v is not None:
                return int(v)
        return int(max_hold_h)

    eq = float(eq0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    blew = False
    blew_day = None
    stopped_min_eq = False
    stopped_min_eq_day: str | None = None
    stop_min_eq_on = bool(stop_at_min_eq)
    open_legs: dict[str, Leg6] = {}
    sl_hist: list[float] = []
    sl_cool_until: dict[str, int] = {}
    tp_block_until: dict[str, int] = {}
    n_enter = n_exit = n_tp = n_sl = n_maxhold = n_skip_cool = 0
    n_skip_sl_cool = 0
    n_skip_tp_reentry = 0
    n_skip_burst = 0
    n_skip_consec = 0
    n_skip_tp_burst = 0
    burst_cool_until = 0
    consec_cool_until = 0
    tp_burst_cool_until = 0
    consec_sl_streak = 0
    n_consec_flat = 0
    n_flat_legs = 0
    sl_hit_ts: list[int] = []
    tp_hit_ts: list[int] = []
    burst_cap = max(0, int(burst_sl_cap or 0))
    burst_cool_ms = (
        int(float(burst_sl_cool_h) * bt.HOUR_MS) if float(burst_sl_cool_h or 0) > 0 else 0
    )
    tp_burst_cap_n = max(0, int(tp_burst_cap or 0))
    tp_burst_win_ms = (
        int(float(tp_burst_win_sec) * 1000) if float(tp_burst_win_sec or 0) > 0 else 0
    )
    tp_burst_cool_ms = (
        int(float(tp_burst_cool_sec) * 1000) if float(tp_burst_cool_sec or 0) > 0 else 0
    )
    consec_cap = max(0, int(consec_sl_cap or 0))
    consec_cool_ms = (
        int(float(consec_sl_cool_h) * bt.HOUR_MS)
        if float(consec_sl_cool_h or 0) > 0
        else 0
    )
    burst_win_ms = bt.DAY_MS  # rolling 24h
    n_intrabar = 0
    n_intrabar_fallback = 0
    n_refill_mid = 0
    n_poll_fill = 0
    n_skip_vol = 0
    n_liq = 0
    n_near_tp = 0
    n_topup = 0
    n_skip_major = 0
    n_skip_bounce = 0
    n_skip_short_worsen = 0
    max_bounce = float(max_bounce_from_low24 or 0.0)
    n_skip_day_melt = 0
    n_day_melt = 0
    n_day_melt_unfreeze = 0
    day_start_mtm = float(eq0)
    day_melted = False
    fullbook_frac = max(0.0, float(fullbook_loss_frac or 0.0))
    fullbook_flat_on = bool(fullbook_loss_flat)
    fullbook_hold_ms = max(0, int(float(fullbook_loss_hold_h or 0.0) * bt.HOUR_MS))
    fullbook_blocked = False
    fullbook_cond_since: int | None = None
    n_fullbook_trip = 0
    n_skip_fullbook = 0
    n_fullbook_flat_legs = 0
    peak_dd_armed = False
    n_peak_dd = 0
    n_skip_peak_dd = 0
    n_peak_dd_flat_legs = 0
    melt_frac = max(0.0, float(daily_loss_frac or 0.0))
    melt_cross_day = bool(daily_loss_cross_day)
    melt_on_trigger = str(daily_loss_on_trigger or "block").strip().lower()
    if melt_on_trigger not in {"block", "half_flat", "full_flat"}:
        melt_on_trigger = "block"
    day_sl_cap = max(0, int(daily_sl_cap or 0))
    n_skip_day_sl_cap = 0
    n_day_sl_cap = 0
    day_sl_count = 0
    soft_cap = max(0, int(daily_sl_soft_cap or 0))
    soft_mult = float(daily_sl_soft_mult if daily_sl_soft_mult is not None else 0.5)
    if soft_mult <= 0 or soft_mult > 1.0:
        soft_mult = 0.5
    n_day_sl_soft = 0
    n_enter_soft = 0
    day_sl_soft_armed = False
    tbull = _norm_trend_act(trend_bull)
    trange = _norm_trend_act(trend_range)
    tbear = _norm_trend_act(trend_bear)
    trend_dir_on = bool(trend_dir)
    long_from_losers_on = bool(long_from_losers)
    short_worsen_on = bool(short_still_worsening)
    rank_h = max(1, int(board_rank_h or 24))
    peak_dd_f = max(0.0, float(peak_dd_frac or 0.0))
    peak_dd_flat_on = bool(peak_dd_flat)
    dual_mode = str(trend_dual or "off").strip().lower()
    if dual_mode not in {"off", "eth", "and", "or", "any", "both"}:
        dual_mode = "off"
    if dual_mode == "both":
        dual_mode = "and"
    if dual_mode == "any":
        dual_mode = "or"
    displace_on = bool(board_displace_filter)
    require_top_all = bool(require_top_n_all_abs)
    range_side_cap = max(0, int(trend_range_side_cap or 0))
    flip_flat_on = bool(trend_flip_flat)
    bull_mode = str(trend_bull_mode or "long").strip().lower()
    if bull_mode not in {"long", "block", "short", "half", "mix"}:
        bull_mode = "long"
    stop_long_thr = max(0.0, float(btc_day_ret_stop_long or 0.0))
    stop_long_bull_only = bool(btc_day_ret_stop_long_bull_only)
    loss_streak_cap = max(0, int(loss_day_streak_cap or 0))
    loss_streak_flat_on = bool(loss_day_streak_flat)
    loss_soft_from = max(0, int(loss_day_soft_from or 0))
    trend_on = trend_dir_on or not (
        tbull == "full" and trange == "full" and tbear == "full"
    )
    trend_act = {"bull": tbull, "range": trange, "bear": tbear}
    trend_closes: list[tuple[str, float]] = []
    regime_by_day: dict[str, str] = {}
    prev_regime: str | None = None
    n_skip_trend = 0
    n_enter_trend_half = 0
    n_enter_long = 0
    n_skip_displace = 0
    n_trend_flip_flat = 0
    n_trend_flip_legs = 0
    n_skip_btc_day_long = 0
    n_skip_loss_streak = 0
    loss_day_streak = 0
    n_loss_streak_flat = 0
    n_loss_streak_flat_legs = 0
    n_enter_loss_soft = 0
    n_enter_by_regime = {"bull": 0, "range": 0, "bear": 0}
    n_hours_by_regime = {"bull": 0, "range": 0, "bear": 0}
    trend_closes: list[tuple[str, float]] = []
    trend_closes_eth: list[tuple[str, float]] = []
    if trend_on:
        if dual_mode == "eth":
            trend_closes = build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
        elif dual_mode in {"and", "or"}:
            trend_closes = build_bj_daily_closes(maps.get("BTC-USDT-SWAP") or {})
            trend_closes_eth = build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
        else:
            tinst = str(trend_inst or "BTC-USDT-SWAP").strip() or "BTC-USDT-SWAP"
            trend_closes = build_bj_daily_closes(maps.get(tinst) or {})
    n_melt_flat_legs = 0
    n_melt_flat_events = 0
    topup_sum = 0.0
    topup_events: list[dict] = []
    trades: list[dict] = []
    fund_pnl_sum = 0.0
    daily_log: list[dict] = []
    prev_day: str | None = None
    snap_mtm = float(eq0)
    snap_enter = snap_tp = snap_sl = snap_maxhold = snap_exit = 0
    day_min_mtm = float(eq0)
    daily_fp = None
    if daily_path:
        pth = Path(daily_path)
        pth.parent.mkdir(parents=True, exist_ok=True)
        daily_fp = pth.open("w", encoding="utf-8-sig", newline="")
        csv.writer(daily_fp).writerow([zh for _k, zh in DAILY_CSV_COLS])
        daily_fp.flush()
    wins = 0
    fund_book = funding if funding is not None else FundingBook()
    inst_stats: dict[str, dict] = {}
    fill_ok_after = 0  # after TP/SL wait poll_ms (may cross hour)
    pending_polls: list[int] = []
    cool_ms = int(float(sl_cool_h) * bt.HOUR_MS) if float(sl_cool_h) > 0 else 0
    tp_mode = str(tp_reentry or "immediate").strip().lower()
    tp_cool_ms = int(float(tp_cool_h) * bt.HOUR_MS) if float(tp_cool_h) > 0 else 0
    win_ms = int(entry_window_sec or 0) * 1000
    if win_ms <= 0 or win_ms >= bt.HOUR_MS:
        win_ms = 0  # 0 = no window (full hour)
    block_first_ms = max(0, int(float(entry_block_first_sec or 0) * 1000))
    if block_first_ms >= bt.HOUR_MS:
        block_first_ms = 0
    block_last_ms = max(0, int(float(entry_block_last_sec or 0) * 1000))
    if block_last_ms >= bt.HOUR_MS:
        block_last_ms = 0
    if intrabar is not None:
        try:
            intrabar.liq_lever = float(lever)
            intrabar.tp_slip = float(SLIP)
            intrabar.sl_slip = float(SLIP)
            # 1m wick at TP/SL price (fill at trigger ± slip); not close-through
            intrabar.tp_through = 0.0
            intrabar.tp_on_close = False
            intrabar.near_tp_frac = float(near_tp_frac or 0)
            intrabar.near_tp_wait_ms = int(float(near_tp_wait_sec or 0) * 1000)
        except Exception:
            pass

    def in_entry_window(now_ts: int, hour_ts: int) -> bool:
        elapsed = int(now_ts) - int(hour_ts)
        if elapsed < 0:
            return False
        if block_first_ms > 0 and elapsed < block_first_ms:
            return False
        if block_last_ms > 0 and elapsed >= bt.HOUR_MS - block_last_ms:
            return False
        if win_ms <= 0:
            return True
        return elapsed < win_ms

    def inst_blocked(inst: str, ts: int) -> str | None:
        if ts < int(sl_cool_until.get(inst) or 0):
            return "sl"
        if ts < int(tp_block_until.get(inst) or 0):
            return "tp"
        return None

    def mark_dd(val: float | None = None) -> None:
        nonlocal peak, min_eq, max_dd, day_min_mtm
        v = float(eq if val is None else val)
        peak = max(peak, v)
        min_eq = min(min_eq, v)
        day_min_mtm = min(day_min_mtm, v)
        if peak > 0:
            max_dd = max(max_dd, (peak - v) / peak * 100.0)

    def flush_day(done_day: str, ts_now: int) -> None:
        nonlocal eq, snap_mtm, snap_enter, snap_tp, snap_sl, snap_maxhold, snap_exit
        nonlocal day_min_mtm, n_topup, topup_sum, blew, day_start_mtm, day_melted, day_sl_count
        nonlocal day_sl_soft_armed, loss_day_streak
        mtm = float(mtm_eq(ts_now))
        mark_dd(mtm)
        day_pnl = mtm - snap_mtm
        if day_pnl < 0:
            loss_day_streak += 1
        else:
            loss_day_streak = 0
        floor = float(topup_floor or 0.0)
        topup = 0.0
        if floor > 0 and mtm < floor:
            topup = floor - mtm
            eq += topup
            mtm = float(mtm_eq(ts_now))
            n_topup += 1
            topup_sum += topup
            blew = False
            eq = max(eq, 0.0)
            topup_events.append(
                {
                    "day": done_day,
                    "ts": int(ts_now),
                    "mtm_before": round(mtm - topup, 2),
                    "topup": round(topup, 2),
                    "mtm_after": round(mtm, 2),
                    "eq_after": round(eq, 2),
                }
            )
            mark_dd(mtm)
        rec = {
            "day": done_day,
            "eq": round(eq, 2),
            "mtm": round(mtm, 2),
            "day_pnl": round(day_pnl, 2),
            "day_ret_pct": round(day_pnl / snap_mtm * 100.0, 3) if snap_mtm else 0.0,
            "dd": round(max_dd, 2),
            "peak": round(peak, 2),
            "min_mtm": round(day_min_mtm, 2),
            "n_enter": n_enter - snap_enter,
            "n_tp": n_tp - snap_tp,
            "n_sl": n_sl - snap_sl,
            "n_maxhold": n_maxhold - snap_maxhold,
            "n_exit": n_exit - snap_exit,
            "n_open": len(open_legs),
            "topup": round(topup, 2),
            "topup_cum": round(topup_sum, 2),
        }
        daily_log.append(rec)
        extra = ""
        if topup > 0:
            extra = f" topup=+{topup:.1f} cum={topup_sum:.1f}"
        if daily_fp is not None:
            print(
                f"  {done_day} mtm={rec['mtm']:.1f} pnl={rec['day_pnl']:+.1f} "
                f"({rec['day_ret_pct']:+.2f}%) dd={rec['dd']:.1f}% "
                f"ent={rec['n_enter']} tp={rec['n_tp']} sl={rec['n_sl']} open={rec['n_open']}"
                f"{extra}",
                flush=True,
            )
            csv.writer(daily_fp).writerow([rec[k] for k, _zh in DAILY_CSV_COLS])
            daily_fp.flush()
        if intrabar is not None and bool(getattr(intrabar, "drop_cache_daily", False)):
            try:
                intrabar.drop_cache()
            except Exception:
                pass
        snap_mtm = mtm
        snap_enter, snap_tp, snap_sl = n_enter, n_tp, n_sl
        snap_maxhold, snap_exit = n_maxhold, n_exit
        day_min_mtm = mtm
        day_start_mtm = mtm
        day_melted = False
        day_sl_count = 0
        day_sl_soft_armed = False
        nonlocal fullbook_blocked
        fullbook_blocked = False
        nonlocal fullbook_cond_since
        fullbook_cond_since = None

    def day_sl_cap_blocks() -> bool:
        nonlocal n_skip_day_sl_cap
        if day_sl_cap <= 0 or day_sl_count < day_sl_cap:
            return False
        n_skip_day_sl_cap += 1
        return True

    def process_day_melt(now_ts: int, day: str) -> bool:
        nonlocal day_melted, n_day_melt, n_day_melt_unfreeze
        nonlocal n_melt_flat_legs, n_melt_flat_events
        if melt_frac <= 0:
            return False
        mtm = float(mtm_eq(now_ts))
        melt_line = day_start_mtm * (1.0 - melt_frac)
        if not day_melted and day_start_mtm > 0:
            if mtm <= melt_line:
                day_melted = True
                n_day_melt += 1
                if melt_on_trigger in {"half_flat", "full_flat"} and open_legs:
                    n_melt_flat_events += 1
                    half = melt_on_trigger == "half_flat"
                    items: list[tuple[float, str, Leg6]] = []
                    for inst, leg in open_legs.items():
                        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
                        row = (maps.get(inst) or {}).get(hour_ts)
                        try:
                            o_h = float(row[1]) if row else leg.o
                        except Exception:
                            o_h = leg.o
                        last = fill_px(inst, o_h, now_ts, fetch=False)
                        if last <= 0:
                            last = o_h
                        ret = _leg_px_ret(leg, last)
                        items.append((ret, inst, leg))
                    items.sort(key=lambda x: x[0])
                    n_close = len(items) if not half else (len(items) + 1) // 2
                    for _, inst, leg in items[:n_close]:
                        if inst not in open_legs:
                            continue
                        open_legs.pop(inst, None)
                        px = fill_px(inst, float(leg.o), int(now_ts))
                        if px <= 0:
                            row = (maps.get(inst) or {}).get(int(now_ts))
                            if row:
                                px = float(row[1])
                        if px <= 0:
                            continue
                        r = _leg_px_ret(leg, px)
                        if close_leg(leg, r, "melt_flat", day, hit_ts=int(now_ts)):
                            return True
                        n_melt_flat_legs += 1
        elif day_melted and not melt_cross_day and mtm > melt_line:
            day_melted = False
            n_day_melt_unfreeze += 1
        return False

    def day_melt_blocks(now_ts: int, day: str) -> bool:
        nonlocal n_skip_day_melt
        if process_day_melt(now_ts, day):
            return True
        if day_melted:
            n_skip_day_melt += 1
            return True
        return False

    def process_peak_dd(now_ts: int, day: str) -> bool:
        """Block (and optionally flatten) when mtm drawdown from peak >= frac."""
        nonlocal peak_dd_armed, n_peak_dd, n_peak_dd_flat_legs
        if peak_dd_f <= 0:
            return False
        mtm = float(mtm_eq(now_ts))
        mark_dd(mtm)
        if peak <= 0:
            return False
        line = float(peak) * (1.0 - peak_dd_f)
        if mtm <= line:
            if not peak_dd_armed:
                peak_dd_armed = True
                n_peak_dd += 1
                if peak_dd_flat_on and open_legs:
                    n_before = len(open_legs)
                    flat_open_legs(day, int(now_ts))
                    n_peak_dd_flat_legs += max(0, n_before - len(open_legs))
            return False
        peak_dd_armed = False
        return False

    def peak_dd_blocks(now_ts: int, day: str) -> bool:
        nonlocal n_skip_peak_dd
        if process_peak_dd(now_ts, day):
            return True
        if peak_dd_armed:
            n_skip_peak_dd += 1
            return True
        return False

    def flat_open_legs(day: str, hit_ts: int, *, skip_inst: str | None = None) -> None:
        nonlocal n_consec_flat, n_flat_legs
        if not open_legs:
            return
        n_consec_flat += 1
        for inst, leg in list(open_legs.items()):
            if skip_inst and inst == skip_inst:
                continue
            px = fill_px(inst, float(leg.o), int(hit_ts))
            if px <= 0:
                row = (maps.get(inst) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            open_legs.pop(inst, None)
            ret = _leg_px_ret(leg, px)
            if close_leg(leg, ret, "consec_flat", day, hit_ts=int(hit_ts)):
                return
            n_flat_legs += 1

    def close_leg(leg: Leg6, ret: float, reason: str, day: str, *, hit_ts: int) -> bool:
        nonlocal eq, blew, blew_day, n_exit, n_tp, n_sl, n_maxhold, wins, fund_pnl_sum, n_liq, n_near_tp
        nonlocal burst_cool_until, consec_cool_until, consec_sl_streak, day_sl_count, n_day_sl_cap
        nonlocal day_sl_soft_armed, n_day_sl_soft, tp_burst_cool_until
        notional = leg.margin * leg.lever
        locked_oth = sum(L.margin for L in open_legs.values())
        avail = max(0.0, float(eq) - locked_oth)
        f_pnl = fund_book.credit(
            leg.inst,
            int(leg.entry_ts),
            int(hit_ts),
            notional,
            avail_eq=avail,
            hedge_max_lever=HEDGE_MAX_LEVER,
        )
        fund_pnl_sum += f_pnl
        pnl = notional * ret - notional * (bt.FEE + SLIP) * 2 + f_pnl
        eq += pnl
        n_exit += 1
        if reason == "liq":
            n_liq += 1
        if reason == "tp":
            n_tp += 1
            consec_sl_streak = 0
            if BOARD_ROTATE_AFTER_TP or tp_mode == "hour":
                until = (int(hit_ts) // bt.HOUR_MS + 1) * bt.HOUR_MS
                prev = int(tp_block_until.get(leg.inst) or 0)
                tp_block_until[leg.inst] = max(prev, until)
            elif tp_mode == "cool" and tp_cool_ms > 0:
                until = int(hit_ts) + tp_cool_ms + 1
                prev = int(tp_block_until.get(leg.inst) or 0)
                tp_block_until[leg.inst] = max(prev, until)
            if tp_burst_cap_n > 0 and tp_burst_win_ms > 0:
                tp_hit_ts.append(int(hit_ts))
                cut = int(hit_ts) - tp_burst_win_ms
                while tp_hit_ts and tp_hit_ts[0] < cut:
                    tp_hit_ts.pop(0)
                if len(tp_hit_ts) >= tp_burst_cap_n and tp_burst_cool_ms > 0:
                    tp_burst_cool_until = max(
                        int(tp_burst_cool_until), int(hit_ts) + tp_burst_cool_ms
                    )
        elif reason == "near_tp":
            n_near_tp += 1
            sl_hist.append(0.0)
        elif reason in ("sl", "liq"):
            n_sl += 1
            day_sl_count += 1
            if day_sl_cap > 0 and day_sl_count == day_sl_cap:
                n_day_sl_cap += 1
            if soft_cap > 0 and day_sl_count >= soft_cap and not day_sl_soft_armed:
                day_sl_soft_armed = True
                n_day_sl_soft += 1
            sl_hist.append(1.0)
            consec_sl_streak += 1
            if consec_cap > 0 and consec_cool_ms > 0 and consec_sl_streak >= consec_cap:
                consec_cool_until = max(
                    int(consec_cool_until), int(hit_ts) + consec_cool_ms
                )
                consec_sl_streak = 0
                if bool(consec_sl_flat):
                    flat_open_legs(day, int(hit_ts))
            if cool_ms > 0:
                # +1ms so the next cool_h hourly bars are blocked on 1H stamps
                until = int(hit_ts) + cool_ms + 1
                prev = int(sl_cool_until.get(leg.inst) or 0)
                sl_cool_until[leg.inst] = max(prev, until)
            if burst_cap > 0:
                sl_hit_ts.append(int(hit_ts))
                cut = int(hit_ts) - burst_win_ms
                while sl_hit_ts and sl_hit_ts[0] < cut:
                    sl_hit_ts.pop(0)
                if burst_cool_ms > 0 and len(sl_hit_ts) >= burst_cap:
                    burst_cool_until = max(
                        int(burst_cool_until), int(hit_ts) + burst_cool_ms
                    )
        elif reason == "maxhold":
            n_maxhold += 1
            sl_hist.append(0.0)
        elif reason == "melt_flat":
            sl_hist.append(0.0)
        else:
            sl_hist.append(0.0)
        sl_hist[:] = sl_hist[-80:]
        if pnl > 0:
            wins += 1
        st = inst_stats.setdefault(
            leg.inst, {"n": 0, "n_sl": 0, "n_tp": 0, "n_win": 0, "pnl": 0.0}
        )
        st["n"] += 1
        st["pnl"] += pnl
        if reason == "sl":
            st["n_sl"] += 1
        if reason == "tp":
            st["n_tp"] += 1
        if pnl > 0:
            st["n_win"] += 1
        if keep_trades:
            trades.append(
                {
                    "inst": leg.inst,
                    "entry_ts": int(leg.entry_ts),
                    "exit_ts": int(hit_ts),
                    "day": day,
                    "reason": reason,
                    "rank_ret": round(float(leg.rank_ret), 6),
                    "side": str(getattr(leg, "side", "short") or "short"),
                    "entry_px": round(float(leg.o), 8),
                    "px_ret": round(float(ret), 6),
                    "pnl": round(float(pnl), 4),
                    "margin": round(float(leg.margin), 4),
                    "hold_h": round((int(hit_ts) - int(leg.entry_ts)) / bt.HOUR_MS, 3),
                    "eq_after": round(float(eq), 4),
                    "mtm_after": round(float(mtm_eq(int(hit_ts))), 4),
                }
            )
        mark_dd()
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            eq = 0.0
            open_legs.clear()
            return True
        return False

    board_by_hour: dict[int, dict] = {}
    board_by_1m: dict[int, dict] = {}
    hit_cache: dict[tuple, tuple[int, float, str, str] | None] = {}
    vol_idx = bt.build_vol_prefix(maps)
    refresh_1m = str(board_refresh or "hour").strip().lower() in {"1m", "live", "live_1m"}
    px1 = px_1m if isinstance(px_1m, dict) else None
    if refresh_1m and not px1:
        raise ValueError("board_refresh=1m requires px_1m close map")

    def board_at_hour(hour_ts: int) -> dict:
        """Frozen open24 at hour open (causal at :00)."""
        hour_ts = int(hour_ts)
        if hour_ts not in board_by_hour:
            board_by_hour[hour_ts] = bt.board_open24(
                maps, hour_ts, vol_idx=vol_idx, rank_h=rank_h
            )
        return board_by_hour[hour_ts]

    def board_at(hour_ts: int) -> dict:
        # displace / short_worsen still use hour-open open24
        return board_at_hour(hour_ts)

    def board_from_1m_closes(t_closed: int) -> dict:
        """Causal mid-hour board: close(t)/close(t-rank_h) on last closed 1m."""
        t_closed = int(t_closed)
        if t_closed in board_by_1m:
            return board_by_1m[t_closed]
        assert px1 is not None
        prev = t_closed - max(1, int(rank_h or 24)) * bt.HOUR_MS
        hour_ts = (t_closed // bt.HOUR_MS) * bt.HOUR_MS
        vol_from = hour_ts - bt.DAY_MS
        min_board_vol = float(bt.GATES.get("min_vol") or 20e6)
        liquid_n = 250
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m1h in maps.items():
            c_now = float((px1.get(inst) or {}).get(t_closed) or 0.0)
            c_prev = float((px1.get(inst) or {}).get(prev) or 0.0)
            if c_now <= 0 or c_prev <= 0:
                continue
            if hour_ts not in m1h:
                continue
            if inst not in vol_idx:
                continue
            vol = bt._vol_range(vol_idx[inst], vol_from, hour_ts)
            if vol < min_board_vol:
                continue
            rets[inst] = c_now / c_prev - 1.0
            vols[inst] = vol
        if liquid_n > 0 and len(vols) > liquid_n:
            keep = set(sorted(vols, key=vols.get, reverse=True)[:liquid_n])
            rets = {k: rets[k] for k in keep}
            vols = {k: vols[k] for k in keep}
        out = {"rets": rets, "vols": vols}
        board_by_1m[t_closed] = out
        return out

    def board_for_fill(now_ts: int) -> dict:
        """Hour-open: open24. Mid-hour with refresh_1m: last closed 1m last/last24h."""
        now_ts = int(now_ts)
        hour_ts = (now_ts // bt.HOUR_MS) * bt.HOUR_MS
        if (not refresh_1m) or now_ts == hour_ts:
            return board_at_hour(hour_ts)
        t_closed = (now_ts // 60_000) * 60_000 - 60_000
        if t_closed < hour_ts:
            return board_at_hour(hour_ts)
        return board_from_1m_closes(t_closed)

    def raw_top_n(hour_ts: int, *, long_board: bool) -> tuple[list[str], dict[str, float]]:
        """Causal TopN by open24 only (no gate) — for displace filter."""
        board = board_at_hour(int(hour_ts))
        rets = dict(board.get("rets") or {})
        if len(rets) < 2:
            return [], rets
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        top = [i for i, _ in ordered[: bt.TOP_N]]
        return top, rets

    def passes_displace(inst: str, hour_ts: int, *, long_board: bool) -> bool:
        """Reject new TopN entrants that only filled vacancies left by leavers.

        Short: leavers rose (open24 up); candidate not a genuine dump vs leavers/own.
        Long: leavers fell (open24 down); candidate not a genuine pump.
        """
        if not displace_on:
            return True
        hour_ts = int(hour_ts)
        prev_ts = hour_ts - bt.HOUR_MS
        now_top, now_rets = raw_top_n(hour_ts, long_board=long_board)
        prev_top, prev_rets = raw_top_n(prev_ts, long_board=long_board)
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
                if float(nr) < float(pr):  # fell off gainers by dumping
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
                return True  # own open24 improved this hour
            return float(cand_now) >= max(leavers_prev)
        if cand_prev is not None and float(cand_now) < float(cand_prev):
            return True  # own open24 worsened
        return float(cand_now) <= min(leavers_prev)

    def pick_targets(now_ts: int, *, long_board: bool = False) -> tuple[list[str], dict]:
        nonlocal n_skip_major, n_skip_displace
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        board = board_for_fill(int(now_ts))
        rets = dict(board.get("rets") or {})
        vols = board.get("vols") or {}
        if len(rets) < 8:
            return [], {}
        # Mainstream up filter only for short crush board (longs want majors up)
        thr = float(skip_major_up or 0)
        if thr > 0 and not long_board:
            btc = rets.get("BTC-USDT-SWAP")
            eth = rets.get("ETH-USDT-SWAP")
            mode = str(skip_major_mode or "both").strip().lower()
            hit = False
            if mode == "btc":
                hit = btc is not None and float(btc) > thr
            elif mode == "eth":
                hit = eth is not None and float(eth) > thr
            elif mode == "either":
                hit = (btc is not None and float(btc) > thr) or (
                    eth is not None and float(eth) > thr
                )
            else:  # both
                hit = (
                    btc is not None
                    and eth is not None
                    and float(btc) > thr
                    and float(eth) > thr
                )
            if hit:
                n_skip_major += 1
                return [], {}
        vals = list(rets.values())
        if max(vals) - min(vals) < bt.GATES["min_disp"]:
            return [], {}
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        # Short board: 跌幅榜原始前 TopN 必须各自 ≤ -min_abs，否则整轮不开
        if require_top_all and not long_board:
            need_n = int(bt.TOP_N)
            thr = float(bt.GATES["min_abs_ret"])
            raw_top = ordered[:need_n]
            if len(raw_top) < need_n or any(float(rr) > -thr for _, rr in raw_top):
                return [], {}
        walked: list[tuple[str, float, float, float, float, float]] = []
        considered = 0
        for inst, rr in ordered:
            if inst_blocked(inst, now_ts):
                continue
            considered += 1
            if considered > bt.TOP_N:
                break
            if inst in deny:
                continue
            ar = abs(rr)
            if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
                continue
            if vols.get(inst, 0) < bt.GATES["min_vol"]:
                continue
            if long_board and float(rr) <= 0:
                continue
            if (not long_board) and float(rr) >= 0:
                continue
            if not passes_displace(inst, hour_ts, long_board=long_board):
                n_skip_displace += 1
                continue
            m = maps.get(inst) or {}
            row = m.get(hour_ts)
            if not row:
                continue
            o = float(row[1])
            h = float(row[2])
            l = float(row[3])
            if o <= 0:
                continue
            walked.append((inst, rr, o, h, l, float(vols.get(inst, 0))))
            if len(walked) >= bt.TOP_N:
                break
        return [x[0] for x in walked], {x[0]: x for x in walked}

    def fill_px(inst: str, hour_open: float, now_ts: int, *, fetch: bool = False) -> float:
        if intrabar is not None:
            last = intrabar.last_px(
                inst, now_ts, maps, fetch=fetch, prefer=("1m",)
            )
            if last > 0:
                return last
        return float(hour_open)

    def mtm_eq(now_ts: int) -> float:
        """Realized cash + unrealized PnL (short or long legs)."""
        u = 0.0
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        for leg in open_legs.values():
            row = (maps.get(leg.inst) or {}).get(hour_ts)
            try:
                o_h = float(row[1]) if row else leg.o
            except Exception:
                o_h = leg.o
            last = fill_px(leg.inst, o_h, now_ts, fetch=False)
            if last <= 0:
                last = o_h
            if last <= 0 or leg.o <= 0:
                continue
            ret = _leg_px_ret(leg, last)
            u += leg.margin * leg.lever * ret
        return eq + u

    def low24_px(inst: str, hour_ts: int) -> float | None:
        """Rolling 24h low from 1H bars (inclusive current hour — BT approx of ticker low24h)."""
        m = maps.get(inst) or {}
        lo: float | None = None
        start = int(hour_ts) - 24 * bt.HOUR_MS
        t = start
        while t <= int(hour_ts):
            row = m.get(t)
            if row:
                try:
                    l = float(row[3])
                except Exception:
                    l = 0.0
                if l > 0:
                    lo = l if lo is None else min(lo, l)
            t += bt.HOUR_MS
        return lo

    def regime_for(day: str) -> str:
        if not trend_on:
            return "range"
        if day not in regime_by_day:
            kw = dict(
                ma_fast=int(trend_ma_fast or 50),
                ma_slow=int(trend_ma_slow or 200),
                rule=str(trend_regime_rule or "stack"),
            )
            if dual_mode in {"and", "or"}:
                ra = trend_regime_at(trend_closes, day, **kw)
                rb = trend_regime_at(trend_closes_eth, day, **kw)
                regime_by_day[day] = combine_trend_regimes(ra, rb, mode=dual_mode)
            else:
                regime_by_day[day] = trend_regime_at(trend_closes, day, **kw)
        return regime_by_day[day]

    def plan_entry(day: str) -> tuple[str, float, bool, str]:
        """Return (side, margin_mult, blocked, regime). Legacy act-string mode."""
        if not trend_on or trend_dir_on:
            return "short", 1.0, False, "range"
        regime = regime_for(day)
        act = trend_act.get(regime, "full")
        if act == "block":
            return "short", 1.0, True, regime
        if act == "long":
            return "long", 1.0, False, regime
        if act == "half":
            return "short", TREND_HALF_MULT, False, regime
        return "short", 1.0, False, regime

    def btc_prior_day_ret(asof_day: str) -> float | None:
        """Prior complete BJ-day BTC close/close (days strictly before asof_day)."""
        xs = [c for d, c in trend_closes if d < asof_day]
        if len(xs) < 2:
            return None
        a, b = float(xs[-2]), float(xs[-1])
        if a <= 0 or b <= 0:
            return None
        return b / a - 1.0

    def long_allowed(day: str, regime: str) -> bool:
        nonlocal n_skip_btc_day_long
        if stop_long_thr <= 0:
            return True
        if stop_long_bull_only and regime != "bull":
            return True
        r = btc_prior_day_ret(day)
        if r is None:
            return True
        if float(r) <= -stop_long_thr:
            n_skip_btc_day_long += 1
            return False
        return True

    def loss_streak_blocks() -> bool:
        nonlocal n_skip_loss_streak
        if loss_streak_cap <= 0:
            return False
        if int(loss_day_streak) >= int(loss_streak_cap):
            n_skip_loss_streak += 1
            return True
        return False

    def maybe_loss_streak_flat(day: str, now_ts: int) -> None:
        nonlocal n_loss_streak_flat, n_loss_streak_flat_legs
        if not loss_streak_flat_on or loss_streak_cap <= 0:
            return
        if int(loss_day_streak) < int(loss_streak_cap):
            return
        if not open_legs:
            return
        n_before = len(open_legs)
        flat_open_legs(day, int(now_ts))
        n_loss_streak_flat += 1
        n_loss_streak_flat_legs += max(0, n_before - len(open_legs))

    def dir_side_jobs(day: str) -> tuple[str, list[tuple[str, int]]]:
        """trend_dir: list of (side, side_slot_cap)."""
        regime = regime_for(day)
        half = (
            int(range_side_cap)
            if range_side_cap > 0
            else max(1, int(max_slots) // 2)
        )
        half = max(1, min(int(max_slots), half))
        if regime == "bull":
            if bull_mode == "block":
                return regime, []
            if bull_mode == "short":
                return regime, [("short", int(max_slots))]
            if bull_mode == "mix":
                jobs_m: list[tuple[str, int]] = [("short", half)]
                if long_allowed(day, regime):
                    jobs_m.append(("long", half))
                return regime, jobs_m
            if bull_mode == "half":
                if not long_allowed(day, regime):
                    return regime, []
                return regime, [("long", half)]
            # long
            if not long_allowed(day, regime):
                return regime, []
            return regime, [("long", int(max_slots))]
        if regime == "bear":
            return regime, [("short", int(max_slots))]
        # range: block = short-only (no long flip); other modes keep half/half
        if bull_mode == "block":
            return regime, [("short", int(max_slots))]
        jobs: list[tuple[str, int]] = [("short", half)]
        if long_allowed(day, regime):
            jobs.append(("long", half))
        return regime, jobs

    def maybe_flip_flat(day: str, now_ts: int) -> None:
        nonlocal prev_regime, n_trend_flip_flat, n_trend_flip_legs
        if not (trend_dir_on and flip_flat_on):
            return
        regime = regime_for(day)
        if prev_regime is None:
            prev_regime = regime
            return
        if regime == prev_regime:
            return
        prev_regime = regime
        if not open_legs:
            return
        n_before = len(open_legs)
        flat_open_legs(day, int(now_ts))
        n_trend_flip_flat += 1
        n_trend_flip_legs += max(0, n_before - len(open_legs))

    def try_enter(
        now_ts: int,
        target_list: list[str],
        target_map: dict,
        *,
        mid: bool,
        day: str,
        entry_side: str = "short",
        trend_mult: float = 1.0,
        regime: str = "range",
        side_slot_cap: int | None = None,
    ) -> None:
        nonlocal n_enter, n_refill_mid, n_skip_sl_cool, n_skip_tp_reentry, n_skip_vol, n_skip_burst, n_skip_consec, n_skip_bounce, n_skip_short_worsen
        nonlocal n_enter_soft, n_enter_trend_half, n_enter_long, n_enter_loss_soft, n_skip_tp_burst
        if int(now_ts) < int(fill_ok_after):
            return
        if day_melt_blocks(now_ts, day):
            return
        if peak_dd_blocks(now_ts, day):
            return
        if loss_streak_blocks():
            return
        if day_sl_cap_blocks():
            return
        if tp_burst_cap_n > 0 and tp_burst_cool_ms > 0 and int(now_ts) < int(tp_burst_cool_until):
            n_skip_tp_burst += 1
            return
        if burst_cap > 0:
            cut = int(now_ts) - burst_win_ms
            while sl_hit_ts and sl_hit_ts[0] < cut:
                sl_hit_ts.pop(0)
            if len(sl_hit_ts) >= burst_cap:
                n_skip_burst += 1
                return
        if burst_cool_ms > 0 and int(now_ts) < int(burst_cool_until):
            n_skip_burst += 1
            return
        if consec_cool_ms > 0 and int(now_ts) < int(consec_cool_until):
            n_skip_consec += 1
            return
        if max(0, max_slots - len(open_legs)) <= 0:
            return
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        if not in_entry_window(now_ts, hour_ts):
            return
        side = "long" if str(entry_side or "short").lower() == "long" else "short"
        if side_slot_cap is not None:
            n_side = sum(
                1
                for L in open_legs.values()
                if str(getattr(L, "side", "short") or "short").lower() == side
            )
            if n_side >= int(side_slot_cap):
                return
        tmult = float(trend_mult) if float(trend_mult) > 0 else 1.0
        mtm = mtm_eq(now_ts)
        if mtm < bt.MIN_EQ:
            return
        free_slots = max(0, max_slots - len(open_legs))
        if side_slot_cap is not None:
            n_side = sum(
                1
                for L in open_legs.values()
                if str(getattr(L, "side", "short") or "short").lower() == side
            )
            free_slots = min(free_slots, max(0, int(side_slot_cap) - n_side))
        if free_slots <= 0:
            return
        candidates: list[str] = []
        for i in target_list:
            if i in open_legs:
                continue
            why = inst_blocked(i, now_ts)
            if why == "sl":
                n_skip_sl_cool += 1
                continue
            if why == "tp":
                n_skip_tp_reentry += 1
                continue
            candidates.append(i)
            if len(candidates) >= free_slots:
                break
        if not candidates:
            return
        locked = sum(L.margin for L in open_legs.values())
        free = max(0.0, mtm - locked)
        slot_budget = mtm * bt.EQUITY_FRAC / float(max_slots)
        soft_on = soft_cap > 0 and day_sl_count >= soft_cap
        loss_soft_on = (
            loss_soft_from > 0 and int(loss_day_streak) >= int(loss_soft_from)
        )
        if soft_on or loss_soft_on:
            slot_budget *= soft_mult
        if tmult < 1.0:
            slot_budget *= tmult
        room = max(0.0, min(free * 0.90, slot_budget * len(candidates)))
        if room < 1.0:
            return
        margin_each = min(slot_budget, room / len(candidates))
        if margin_each < MIN_MARGIN:
            return
        for inst in candidates:
            if side_slot_cap is not None:
                n_side = sum(
                    1
                    for L in open_legs.values()
                    if str(getattr(L, "side", "short") or "short").lower() == side
                )
                if n_side >= int(side_slot_cap):
                    break
            if len(open_legs) >= max_slots:
                break
            row = target_map[inst]
            rr = float(row[1])
            o = float(row[2])
            vol24 = float(row[5]) if len(row) > 5 else 0.0
            px = fill_px(inst, o, now_ts)
            if px <= 0:
                continue
            thin = min(4.0, 50e6 / max(vol24, 5e6)) if vol24 > 0 else 2.0
            if side == "long":
                px = px * (1.0 + ENTRY_SLIP * thin)
            else:
                px = px * (1.0 - ENTRY_SLIP * thin)
            if px <= 0:
                continue
            if max_bounce > 0 and side == "short":
                lo24 = low24_px(inst, hour_ts)
                if lo24 and lo24 > 0:
                    bounce = (px - lo24) / lo24
                    if bounce > max_bounce:
                        n_skip_bounce += 1
                        continue
            if short_worsen_on and side == "short":
                # Causal: open24 must be worse than prior hour (仍在砸，非已翘).
                prev_board = board_at(int(hour_ts) - bt.HOUR_MS)
                prev_r = (prev_board.get("rets") or {}).get(inst)
                if prev_r is not None and float(rr) >= float(prev_r):
                    n_skip_short_worsen += 1
                    continue
            margin = float(margin_each)
            if vol24 > 0 and VOL_NOTIONAL_FRAC > 0:
                _l_ = _cur_lever(now_ts)
                cap_m = vol24 * VOL_NOTIONAL_FRAC / max(_l_, 1e-9)
                if soft_on or loss_soft_on:
                    cap_m *= soft_mult
                if tmult < 1.0:
                    cap_m *= tmult
                if cap_m < MIN_MARGIN:
                    n_skip_vol += 1
                    continue
                margin = min(margin, cap_m)
            if margin < MIN_MARGIN:
                n_skip_vol += 1
                continue
            open_legs[inst] = Leg6(
                inst=inst,
                entry_ts=now_ts,
                o=px,
                margin=margin,
                rank_ret=rr,
                side=side,
                lever=_cur_lever(now_ts),
                max_hold_h=_cur_max_hold_h(now_ts),
            )
            n_enter += 1
            if side == "long":
                n_enter_long += 1
            if soft_on:
                n_enter_soft += 1
            if loss_soft_on:
                n_enter_loss_soft += 1
            if tmult < 1.0:
                n_enter_trend_half += 1
            if trend_on:
                n_enter_by_regime[regime] = int(n_enter_by_regime.get(regime, 0)) + 1
            if mid:
                n_refill_mid += 1

    def next_hit(leg: Leg6, hour_ts: int) -> tuple[int, float, str, str] | None:
        nonlocal n_intrabar, n_intrabar_fallback
        side = str(getattr(leg, "side", "short") or "short").lower()
        key = (leg.inst, int(leg.entry_ts), int(hour_ts), side)
        if key in hit_cache:
            return hit_cache[key]
        row = (maps.get(leg.inst) or {}).get(hour_ts)
        out: tuple[int, float, str, str] | None = None
        if intrabar is not None:
            hit = intrabar.first_touch(
                leg.inst,
                hour_ts,
                entry=leg.o,
                entry_ts=leg.entry_ts,
                tp=tp,
                sl=sl,
                hour_row=row,
                side=side,
            )
            if hit is not None:
                n_intrabar += 1
                if str(hit[3]).startswith("1H_fallback"):
                    n_intrabar_fallback += 1
                out = hit
        elif row and int(leg.entry_ts) <= int(hour_ts):
            h_b, l_b = float(row[2]), float(row[3])
            if side == "long":
                liq_px = leg.o * (1.0 - 1.0 / max(leg.lever, 1e-9))
                can_sl = l_b <= leg.o * (1.0 - sl)
                can_tp = tp > 0 and h_b >= leg.o * (1.0 + tp)
                # conservative: SL before TP on 1H dual-touch
                if l_b <= liq_px and not can_sl:
                    out = (int(hour_ts) + 1, (l_b - leg.o) / leg.o, "liq", "1H")
                elif can_sl:
                    out = (int(hour_ts) + 1, -sl, "sl", "1H")
                elif can_tp:
                    out = (int(hour_ts) + 1, tp, "tp", "1H")
            else:
                liq_px = leg.o * (1.0 + 1.0 / max(leg.lever, 1e-9))
                can_sl = h_b >= leg.o * (1.0 + sl)
                can_tp = tp > 0 and l_b <= leg.o * (1.0 - tp)
                if h_b >= liq_px and not can_sl:
                    out = (int(hour_ts) + 1, (leg.o - h_b) / leg.o, "liq", "1H")
                elif can_sl:
                    out = (int(hour_ts) + 1, -sl, "sl", "1H")
                elif can_tp:
                    out = (int(hour_ts) + 1, tp, "tp", "1H")
        hit_cache[key] = out
        return out

    for ts in stamps:
        if (blew or eq <= 0) and float(topup_floor or 0.0) <= 0:
            break
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        day = dt.strftime("%Y-%m-%d")
        if trend_on:
            rg = regime_for(day)
            n_hours_by_regime[rg] = int(n_hours_by_regime.get(rg, 0)) + 1
        if prev_day is None:
            prev_day = day
            snap_mtm = float(eq)
            day_min_mtm = float(eq)
            day_start_mtm = float(eq)
            day_melted = False
            day_sl_count = 0
            day_sl_soft_armed = False
            fullbook_blocked = False
            fullbook_cond_since = None
        elif day != prev_day:
            flush_day(prev_day, ts)
            prev_day = day
            if bool(daily_reset_cool):
                # 重置所有冷却计数器和连亏计数（不平仓）
                sl_cool_until.clear()
                tp_block_until.clear()
                consec_sl_streak = 0
                consec_cool_until = 0
                tp_burst_cool_until = 0
                if tp_hit_ts:
                    tp_hit_ts.clear()
                sl_hit_ts.clear()

        if stop_min_eq_on and not open_legs and float(mtm_eq(ts)) < bt.MIN_EQ:
            if prev_day:
                flush_day(prev_day, ts)
            stopped_min_eq = True
            stopped_min_eq_day = prev_day or day
            break

        maybe_flip_flat(day, ts)
        maybe_loss_streak_flat(day, ts)
        process_peak_dd(ts, day)

        def try_fullbook_loss(now_ts: int) -> None:
            nonlocal fullbook_blocked, n_fullbook_trip, n_fullbook_flat_legs
            nonlocal fullbook_cond_since
            if fullbook_frac <= 0 or fullbook_blocked:
                return
            need = max(1, int(math.ceil(fullbook_frac * float(max_slots) - 1e-12)))
            cond = False
            if len(open_legs) >= int(max_slots):
                losing = 0
                for L in open_legs.values():
                    row = (maps.get(L.inst) or {}).get(int(now_ts))
                    if not row:
                        continue
                    px = float(row[1])
                    if px <= 0:
                        continue
                    if _leg_px_ret(L, px) < 0:
                        losing += 1
                cond = losing >= need
            if not cond:
                fullbook_cond_since = None
                return
            if fullbook_cond_since is None:
                fullbook_cond_since = int(now_ts)
                if fullbook_hold_ms > 0:
                    return
            elif fullbook_hold_ms > 0 and int(now_ts) - int(fullbook_cond_since) < fullbook_hold_ms:
                return
            fullbook_blocked = True
            fullbook_cond_since = None
            n_fullbook_trip += 1
            if fullbook_flat_on and open_legs:
                n_before = len(open_legs)
                flat_open_legs(day, int(now_ts))
                n_fullbook_flat_legs += max(0, n_before - len(open_legs))

        # 1) Flatten max-hold at hour OPEN (price known). Do not use this hour's H/L yet.
        for inst, leg in list(open_legs.items()):
            if ts - leg.entry_ts < leg.max_hold_h * bt.HOUR_MS:
                continue
            row = (maps.get(inst) or {}).get(ts)
            open_legs.pop(inst, None)
            if row and float(row[1]) > 0:
                if close_leg(leg, _leg_px_ret(leg, float(row[1])), "maxhold", day, hit_ts=ts):
                    break
        if blew and float(topup_floor or 0.0) <= 0:
            break

        try_fullbook_loss(ts)

        # 2) Board + fill free slots at hour OPEN (open24 + open px — causal).
        cool_blocked = False
        if cool and len(sl_hist) >= 5:
            if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                cool_blocked = True

        def do_fills(now_ts: int, *, mid: bool) -> None:
            nonlocal n_skip_trend, n_skip_fullbook
            if cool_blocked:
                return
            if fullbook_blocked:
                n_skip_fullbook += 1
                return
            process_day_melt(now_ts, day)
            process_peak_dd(now_ts, day)
            if trend_dir_on:
                regime, jobs = dir_side_jobs(day)
                for side, cap in jobs:
                    if len(open_legs) >= max_slots:
                        break
                    # long: default 涨幅榜; long_from_losers → 跌幅榜开多
                    if side == "long":
                        use_gainer_board = not long_from_losers_on
                    else:
                        use_gainer_board = False
                    tl, tm = pick_targets(now_ts, long_board=use_gainer_board)
                    try_enter(
                        now_ts,
                        tl,
                        tm,
                        mid=mid,
                        day=day,
                        entry_side=side,
                        trend_mult=1.0,
                        regime=regime,
                        side_slot_cap=int(cap),
                    )
                return
            side, tmult, trend_blocked, regime = plan_entry(day)
            if trend_blocked:
                n_skip_trend += 1
                return
            if side == "long":
                use_gainer_board = not long_from_losers_on
            else:
                use_gainer_board = False
            tl, tm = pick_targets(now_ts, long_board=use_gainer_board)
            try_enter(
                now_ts,
                tl,
                tm,
                mid=mid,
                day=day,
                entry_side=side,
                trend_mult=tmult,
                regime=regime,
            )

        if cool_blocked and max(0, max_slots - len(open_legs)) > 0:
            # shadow cool accounting uses short board for legacy parity
            tl, tm = pick_targets(ts, long_board=False)
            if tl:
                n_skip_cool += 1
                n_sl_cf = 0
                for inst in tl[: max(1, max_slots - len(open_legs))]:
                    row = tm[inst]
                    o, h = float(row[2]), float(row[3])
                    if h >= o * (1.0 + sl):
                        n_sl_cf += 1
                sl_hist.append(n_sl_cf / max(len(tl[:max_slots]), 1))
                sl_hist[:] = sl_hist[-80:]
        else:
            do_fills(ts, mid=False)
            try_fullbook_loss(ts)

        # 3) Path + poll_ms polls. After TP/SL wait exactly poll_ms (may be next hour).
        t_end = ts + bt.HOUR_MS
        span = win_ms if win_ms > 0 else bt.HOUR_MS
        n_polls = max(1, span // poll_ms)
        grid = [ts + poll_ms * i for i in range(1, n_polls)]
        grid = [p for p in grid if in_entry_window(p, ts)]
        extra = [p for p in pending_polls if ts <= p < t_end]
        pending_polls = [p for p in pending_polls if p >= t_end]
        polls = sorted(set(grid + extra))
        poll_i = 0
        for _ in range(len(polls) + 48):
            if blew or eq <= 0:
                break
            events: list[tuple[int, str, float, str]] = []
            for inst, leg in open_legs.items():
                hit = next_hit(leg, ts)
                if hit is None:
                    continue
                t_hit, ret, reason, _src = hit
                if t_hit < max(int(leg.entry_ts), ts) or t_hit >= t_end:
                    continue
                events.append((int(t_hit), inst, float(ret), str(reason)))
            events.sort(key=lambda x: x[0])
            next_exit = events[0][0] if events else None
            melt_check_ts = int(next_exit) if next_exit is not None else (
                int(polls[poll_i]) if poll_i < len(polls) else min(t_end - 1, ts + poll_ms)
            )
            if process_day_melt(melt_check_ts, day):
                break
            if process_peak_dd(melt_check_ts, day):
                break
            free = max(0, max_slots - len(open_legs))
            can_fill = (not cool_blocked) and (not peak_dd_armed) and free > 0
            if can_fill:
                while poll_i < len(polls) and int(polls[poll_i]) < int(fill_ok_after):
                    poll_i += 1
                next_poll = polls[poll_i] if poll_i < len(polls) else None
            else:
                next_poll = None
            if next_poll is not None and (next_exit is None or next_poll <= next_exit):
                before = n_enter
                do_fills(next_poll, mid=True)
                n_poll_fill += max(0, n_enter - before)
                poll_i += 1
                continue
            if not events:
                break
            t_hit, inst, ret, reason = events[0]
            if inst not in open_legs:
                continue
            leg = open_legs.pop(inst)
            if close_leg(leg, ret, reason, day, hit_ts=t_hit):
                break
            mark_dd(mtm_eq(t_hit))
            process_day_melt(t_hit, day)
            process_peak_dd(t_hit, day)
            refill_at = int(t_hit) + poll_ms
            fill_ok_after = max(int(fill_ok_after), refill_at)
            if refill_at < t_end and in_entry_window(refill_at, ts):
                polls = sorted(set(polls + [refill_at]))
                poll_i = next((i for i, p in enumerate(polls) if p >= refill_at), len(polls))
            elif refill_at >= t_end:
                pending_polls.append(refill_at)

    # End-of-window: either force-flat, or keep open and mark MTM (unrealized in equity).
    end_ts = int(stamps[-1]) + bt.HOUR_MS - 1 if stamps else 0
    n_eod = 0
    if open_legs and stamps and bool(eod_flat):
        ts = stamps[-1]
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        for inst, leg in list(open_legs.items()):
            px = fill_px(inst, float(leg.o), int(end_ts), fetch=False)
            if px <= 0:
                row = (maps.get(inst) or {}).get(ts)
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            open_legs.pop(inst, None)
            close_leg(leg, _leg_px_ret(leg, px), "eod", day, hit_ts=int(end_ts))
            n_eod += 1
        open_legs.clear()

    if prev_day and stamps:
        flush_day(prev_day, int(end_ts))
    if daily_fp is not None:
        daily_fp.close()

    mtm_end = float(mtm_eq(int(end_ts))) if stamps else float(eq)
    # Day-window / no eod_flat: report MTM so open unrealized counts in equity.
    eq_report = mtm_end if (not bool(eod_flat) or open_legs) else float(eq)
    # After eod_flat, eq already includes realized; mtm_end == eq when flat.
    if bool(eod_flat):
        eq_report = float(eq)

    return {
        "equity0": eq0,
        "equity_end": round(eq_report, 2),
        "equity_end_realized": round(float(eq), 2),
        "equity_end_mtm": round(mtm_end, 2),
        "pnl": round(eq_report - eq0 - topup_sum, 2),
        "ret_pct": round((eq_report - eq0 - topup_sum) / eq0 * 100.0, 2) if eq0 else 0.0,
        "n_open_end": len(open_legs),
        "n_eod_flat": n_eod,
        "eod_flat": bool(eod_flat),
        "topup_floor": float(topup_floor or 0.0),
        "n_topup": n_topup,
        "topup_sum": round(topup_sum, 2),
        "capital_in": round(float(eq0) + topup_sum, 2),
        "net_vs_capital": round(eq_report - float(eq0) - topup_sum, 2),
        "topup_events": topup_events,
        "trades": trades if keep_trades else [],
        "open_legs_end": (
            [
                {
                    "inst": L.inst,
                    "side": str(getattr(L, "side", "short") or "short"),
                    "entry_ts": int(L.entry_ts),
                    "entry_px": round(float(L.o), 8),
                    "rank_ret": round(float(L.rank_ret), 6),
                    "margin": round(float(L.margin), 4),
                    "last_px": round(
                        float(fill_px(L.inst, float(L.o), int(end_ts))), 8
                    ),
                    "u_pnl": round(
                        float(L.margin)
                        * float(L.lever)
                        * float(
                            _leg_px_ret(
                                L,
                                fill_px(L.inst, float(L.o), int(end_ts)) or float(L.o),
                            )
                        ),
                        4,
                    ),
                }
                for L in open_legs.values()
            ]
            if keep_trades and open_legs
            else []
        ),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "stopped_min_eq": stopped_min_eq,
        "stopped_min_eq_day": stopped_min_eq_day,
        "stop_at_min_eq": stop_min_eq_on,
        "n_enter": n_enter,
        "n_exit": n_exit,
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_maxhold": n_maxhold,
        "n_skip_cool": n_skip_cool,
        "n_skip_sl_cool": n_skip_sl_cool,
        "n_skip_tp_reentry": n_skip_tp_reentry,
        "n_skip_burst": n_skip_burst,
        "burst_sl_cap": burst_cap,
        "burst_sl_cool_h": float(burst_sl_cool_h or 0),
        "n_skip_consec": n_skip_consec,
        "consec_sl_cap": consec_cap,
        "consec_sl_cool_h": float(consec_sl_cool_h or 0),
        "consec_sl_flat": bool(consec_sl_flat),
        "n_consec_flat": n_consec_flat,
        "n_flat_legs": n_flat_legs,
        "daily_loss_frac": melt_frac,
        "daily_loss_cross_day": melt_cross_day,
        "daily_loss_on_trigger": melt_on_trigger,
        "n_skip_day_melt": n_skip_day_melt,
        "n_day_melt": n_day_melt,
        "n_day_melt_unfreeze": n_day_melt_unfreeze,
        "n_fullbook_trip": n_fullbook_trip,
        "n_skip_fullbook": n_skip_fullbook,
        "n_fullbook_flat_legs": n_fullbook_flat_legs,
        "fullbook_loss_frac": fullbook_frac,
        "n_melt_flat_events": n_melt_flat_events,
        "n_melt_flat_legs": n_melt_flat_legs,
        "daily_sl_cap": day_sl_cap,
        "n_skip_day_sl_cap": n_skip_day_sl_cap,
        "n_day_sl_cap": n_day_sl_cap,
        "daily_sl_soft_cap": soft_cap,
        "daily_sl_soft_mult": soft_mult if soft_cap > 0 else 0.0,
        "n_day_sl_soft": n_day_sl_soft,
        "n_enter_soft": n_enter_soft,
        "trend_on": trend_on,
        "trend_dir": trend_dir_on,
        "long_from_losers": long_from_losers_on,
        "short_still_worsening": short_worsen_on,
        "n_skip_short_worsen": n_skip_short_worsen,
        "board_rank_h": rank_h,
        "board_refresh": "1m" if refresh_1m else "hour",
        "peak_dd_frac": peak_dd_f,
        "peak_dd_flat": peak_dd_flat_on if peak_dd_f > 0 else False,
        "n_peak_dd": n_peak_dd,
        "n_skip_peak_dd": n_skip_peak_dd,
        "n_peak_dd_flat_legs": n_peak_dd_flat_legs,
        "board_displace_filter": displace_on,
        "require_top_n_all_abs": require_top_all,
        "trend_range_side_cap": int(range_side_cap) if range_side_cap > 0 else max(1, int(max_slots) // 2),
        "trend_flip_flat": flip_flat_on,
        "trend_bull_mode": bull_mode,
        "btc_day_ret_stop_long": stop_long_thr,
        "btc_day_ret_stop_long_bull_only": stop_long_bull_only,
        "n_skip_btc_day_long": n_skip_btc_day_long,
        "loss_day_streak_cap": loss_streak_cap,
        "loss_day_streak_flat": loss_streak_flat_on,
        "loss_day_soft_from": loss_soft_from,
        "n_skip_loss_streak": n_skip_loss_streak,
        "n_loss_streak_flat": n_loss_streak_flat,
        "n_loss_streak_flat_legs": n_loss_streak_flat_legs,
        "n_enter_loss_soft": n_enter_loss_soft,
        "n_trend_flip_flat": n_trend_flip_flat,
        "n_trend_flip_legs": n_trend_flip_legs,
        "trend_bull": tbull,
        "trend_range": trange,
        "trend_bear": tbear,
        "trend_inst": str(trend_inst or "BTC-USDT-SWAP"),
        "trend_dual": dual_mode,
        "trend_ma_fast": int(trend_ma_fast or 50),
        "trend_ma_slow": int(trend_ma_slow or 200),
        "trend_regime_rule": str(trend_regime_rule or "stack"),
        "n_skip_trend": n_skip_trend,
        "n_skip_displace": n_skip_displace,
        "n_enter_trend_half": n_enter_trend_half,
        "n_enter_long": n_enter_long,
        "n_enter_by_regime": dict(n_enter_by_regime),
        "n_hours_by_regime": dict(n_hours_by_regime),
        "tp_reentry": tp_mode,
        "tp_cool_h": float(tp_cool_h),
        "tp_burst_cap": tp_burst_cap_n,
        "tp_burst_win_sec": float(tp_burst_win_sec or 0),
        "tp_burst_cool_sec": float(tp_burst_cool_sec or 0),
        "n_skip_tp_burst": n_skip_tp_burst,
        "n_intrabar": n_intrabar,
        "n_intrabar_fallback": n_intrabar_fallback,
        "n_refill_mid": n_refill_mid,
        "n_poll_fill": n_poll_fill,
        "poll_sec": float(poll_ms) / 1000.0,
        "n_skip_vol": n_skip_vol,
        "n_skip_major": n_skip_major,
        "max_bounce_from_low24": max_bounce,
        "n_skip_bounce": n_skip_bounce,
        "skip_major_up": float(skip_major_up or 0),
        "skip_major_mode": str(skip_major_mode or "both"),
        "n_liq": n_liq,
        "n_near_tp": n_near_tp,
        "n_hedge": getattr(fund_book, "n_hedge", 0),
        "n_hedge_fail": getattr(fund_book, "n_hedge_fail", 0),
        "n_tp_miss": int(getattr(intrabar, "n_tp_miss", 0) or 0) if intrabar is not None else 0,
        "fund_pnl": round(fund_pnl_sum, 2),
        "slip": SLIP,
        "entry_slip": ENTRY_SLIP,
        "vol_notional_frac": VOL_NOTIONAL_FRAC,
        "sl_cool_h": float(sl_cool_h),
        "inst_stats": inst_stats,
        "win_exit_pct": round(wins / max(n_exit, 1) * 100.0, 1),
        "max_slots": max_slots,
        "tp": tp,
        "sl": sl,
        "max_hold_h": max_hold_h,
        "daily": daily_log,
        "range": (
            f"{datetime.fromtimestamp(stamps[0]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
            f"->{datetime.fromtimestamp(stamps[-1]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
        )
        if stamps
        else "",
    }


def baseline_live_tp(panel, deny, maps, days: int) -> dict:
    """BJ00/01 samehour + TP3% SL10% compound N_WIN=2."""
    old_sl = tpmod.SL
    tpmod.SL = SL
    bt.N_WIN = 2
    try:
        sess = hold.build_sessions_hold(panel, deny, hold_h=None)
        cut = sess[-1].ts - days * bt.DAY_MS
        w = [s for s in sess if s.ts >= cut] or sess
        r = tpmod.simulate_tp(w, maps, tp=TP, cool=True)
        r.pop("legs", None)
        r["range"] = f"{w[0].day}->{w[-1].day}"
        return r
    finally:
        tpmod.SL = old_sl


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    print(
        f"6-slot anytime | TP{int(TP*100)}% SL{int(SL*100)}% hold≤{MAX_HOLD_H}H | "
        f"insts={len(panel)} deny={len(deny)} hours={len(stamps)}",
        flush=True,
    )

    windows = [("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365)]
    report = {
        "lookahead": False,
        "rule": {
            "rank": "open24 every 1H",
            "enter": "Top3→gate when free slot among 6",
            "exit": "TP3% / SL10% / maxhold 24h",
            "sizing": "eq*0.95/6 per slot",
            "no_bj_hour_limit": True,
        },
        "variants": {},
    }
    lines = [
        "全天监测上榜 · 最多6仓 · 现网 TP3%/SL10%/deny/cool · 最长持仓24h",
        "对比：现网 BJ00/01 同点~24h + 同 TP/SL",
        "",
    ]

    hdr = (
        f"{'var':>22} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>12} "
        f"{'1y_dd':>7} {'ent1y':>6} blew"
    )
    print(hdr, flush=True)
    lines.append(hdr)

    # continuous 6-slot
    block6 = {}
    for lab, days in windows:
        t0 = last - days * bt.DAY_MS
        block6[lab] = simulate_6slot(
            maps, stamps, deny, cool=True, t0=t0, t1=last + 1
        )
    report["variants"]["anytime_6slot_tp3_sl10"] = block6
    r = block6
    row = (
        f"{'anytime_6slot':>22} {r['1m']['pnl']:+10.1f} {r['3m']['pnl']:+10.1f} "
        f"{r['6m']['pnl']:+10.1f} {r['1y']['pnl']:+12.1f} "
        f"{r['1y']['dd']:7.1f} {r['1y']['n_enter']:6d} {r['1y']['blew']}"
    )
    print(row, flush=True)
    lines.append(row)
    lines.append(
        f"  1y tp={r['1y']['n_tp']} sl={r['1y']['n_sl']} "
        f"maxhold={r['1y']['n_maxhold']} cool={r['1y']['n_skip_cool']} "
        f"range={r['1y']['range']}"
    )

    # also: onboard/offboard (old) with TP/SL for reference — skip, user asked 现网
    # baseline live
    base = {}
    for lab, days in windows:
        base[lab] = baseline_live_tp(panel, deny, maps, days)
    report["variants"]["live_BJ00_01_tp3_sl10"] = base
    row = (
        f"{'live_BJ00_01':>22} {base['1m']['pnl']:+10.1f} {base['3m']['pnl']:+10.1f} "
        f"{base['6m']['pnl']:+10.1f} {base['1y']['pnl']:+12.1f} "
        f"{base['1y']['dd']:7.1f} {base['1y'].get('n_trade_sessions', 0):6d} "
        f"{base['1y']['blew']}"
    )
    print(row, flush=True)
    lines.append(row)

    # random 12 for 6-slot
    print("\nrandom 12×1y anytime_6slot…", flush=True)
    lines.append("")
    lines.append("## random 12×1y anytime_6slot")
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    # sample from daily-ish: take every 24th stamp candidates
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    samples = []
    for i, t0 in enumerate(starts, 1):
        rr = simulate_6slot(
            maps, stamps, deny, cool=True, t0=t0, t1=t0 + YEAR
        )
        samples.append(rr)
        row = (
            f"{i:2d} {rr.get('range','')} pnl={rr['pnl']:+.1f} "
            f"eq={rr['equity_end']:.1f} dd={rr['dd']:.1f} blew={rr['blew']}"
        )
        print(row, flush=True)
        lines.append(row)
    pnls = [s["pnl"] for s in samples]
    summ = {
        "n": len(samples),
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med": round(sorted(pnls)[len(pnls) // 2], 1) if pnls else 0,
        "mean": round(sum(pnls) / len(pnls), 1) if pnls else 0,
        "min": round(min(pnls), 1) if pnls else 0,
        "max": round(max(pnls), 1) if pnls else 0,
    }
    report["random12_anytime_6slot"] = {"summary": summ, "samples": samples}
    # baseline random12 live for same starts — rebuild sessions once
    print("\nrandom 12×1y live_BJ00_01…", flush=True)
    lines.append("")
    lines.append("## random 12×1y live_BJ00_01")
    old_sl = tpmod.SL
    tpmod.SL = SL
    bt.N_WIN = 2
    sess = hold.build_sessions_hold(panel, deny, hold_h=None)
    live_samples = []
    try:
        for i, t0 in enumerate(starts, 1):
            w = [s for s in sess if t0 <= s.ts < t0 + YEAR]
            if len(w) < 40:
                continue
            rr = tpmod.simulate_tp(w, maps, tp=TP, cool=True)
            rr.pop("legs", None)
            rr["range"] = f"{w[0].day}->{w[-1].day}"
            live_samples.append(rr)
            row = (
                f"{i:2d} {rr['range']} pnl={rr['pnl']:+.1f} "
                f"eq={rr['equity_end']:.1f} dd={rr['dd']:.1f} blew={rr['blew']}"
            )
            print(row, flush=True)
            lines.append(row)
    finally:
        tpmod.SL = old_sl
    lpnls = [s["pnl"] for s in live_samples]
    lsumm = {
        "n": len(live_samples),
        "pos": sum(1 for p in lpnls if p > 0),
        "blew": sum(1 for s in live_samples if s.get("blew")),
        "med": round(sorted(lpnls)[len(lpnls) // 2], 1) if lpnls else 0,
        "mean": round(sum(lpnls) / len(lpnls), 1) if lpnls else 0,
        "min": round(min(lpnls), 1) if lpnls else 0,
        "max": round(max(lpnls), 1) if lpnls else 0,
    }
    report["random12_live_BJ00_01"] = {"summary": lsumm, "samples": live_samples}

    verdict = (
        f"anytime6slot last1y={block6['1y']['pnl']} r12={summ['pos']}/{summ['n']} "
        f"med={summ['med']} | live last1y={base['1y']['pnl']} "
        f"r12={lsumm['pos']}/{lsumm['n']} med={lsumm['med']}"
    )
    print(verdict, flush=True)
    lines.append("")
    lines.append(verdict)
    report["verdict"] = verdict

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
