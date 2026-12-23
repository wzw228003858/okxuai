#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Continuous board monitor: enter when Top3→gate, max 6 slots, live TP/SL.

NO look-ahead (open24). No BJ00/01 restriction — every 1H:
  enter if on board + free slot among 6
  exit: fixed TP OFF (NO_FIXED_TP_PCT; trail wins) / hard SL /
        max_hold omit-default MAX_HOLD_H=24 (F passes MAX_HOLD_DISABLED_H=0)
  size: margin = mtm*0.95 / 6 (per new fill, free-capped; mtm≈live totalEq)
  cool+shadow on entry skips

Compare vs live BJ00/01 samehour + TP3%/SL10% (N_WIN=2).
Also random 12×1y on the 6-slot continuous variant.
"""
from __future__ import annotations

import csv
import json
import math
import os
import random
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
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
# --- Exit / hold (explicit; do not treat as missing knobs) ---
# Fixed take-profit OFF. F / board-crush wins exit via trail_arm/trail_gap only.
NO_FIXED_TP_PCT = 0.0
TP = NO_FIXED_TP_PCT  # legacy alias for older callers / simulate_tp
SL = 0.10
# max_hold_h <= 0 ⇒ time-flat DISABLED (not “hold for 0 hours”).
MAX_HOLD_DISABLED_H = 0
# Legacy default only when a caller omits max_hold_h; F stacks pass DISABLED.
MAX_HOLD_H = 24
# simulate_6slot(cool=) default is ON; F oldpath passes False intentionally.
PAST5_COOL_DEFAULT = True
PAST5_COOL_OFF = False
# Live SL/trail child = market (slOrdPx=-1). Default BT exit_slip = this.
# Pass exit_slip=0 or BT_EXIT_SLIP=0 for limit-at-trigger studies.
SLIP = 0.0015
# Adverse on entry fill px (thin-scaled). Not also deducted in the fee term.
ENTRY_SLIP = 0.0008
# SL trigger at price sl (10% → ~50% margin @5x). Book that margin fraction, then
# add exit_slip on top (default was 0.60 lump that folded slip in).
SL_BOOK_MARGIN = float(os.environ.get("BT_SL_BOOK_MARGIN", "0.50") or 0.50)
VOL_NOTIONAL_FRAC = 0.0002  # cap notional at 0.02% of causal 24h quote vol
HEDGE_MAX_LEVER = 20.0
BOARD_ROTATE_AFTER_TP = False  # live: after TP wait 30s, same hour / same inst can refill
MIN_MARGIN = 5.0
POLL_MS = 30_000  # live poll_sec=30; 1m last cached per (inst, hour) not 250×1m every poll


def max_hold_time_flat_on(hold_h: float | int | None) -> bool:
    """True only when a positive hold budget is configured."""
    return float(hold_h or 0.0) > 0.0


def fixed_tp_on(tp_pct: float | None) -> bool:
    """True when a fixed take-profit % is armed (F stacks: always False)."""
    return float(tp_pct or 0.0) > 0.0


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
    ("n_trail", "当日移动止损"),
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
    peak_ret: float = 0.0  # best unrealized px_ret since entry (trail)
    peak_ts: int = 0  # ms when peak_ret last raised (peak-stall cuts)
    mae_ret: float = 0.0  # worst unrealized adverse px_ret since entry
    # trail_split_2: after first half trail, True until rejoin or second-half flat.
    trail_half_done: bool = False
    trail_parked_margin: float = 0.0  # margin closed at stage1; restorable on rejoin
    trail_floor_snap: float = 0.0  # floor (px_ret) at stage1 (legacy / clear zone)
    trail_peak_snap: float = 0.0  # peak ret at stage1
    trail_peak_px: float = 0.0  # absolute peak px at stage1; rejoin target
    trail_floor_px: float = 0.0  # absolute floor px at stage1; stage2 level
    trail_half_need_clear: bool = False  # True until px leaves floor zone (no instant stage2)
    trail_stage1_ts: int = 0  # ms of first half flat; next trail only after this
    # trail_confirm: first touch arms; flat only after confirm_ts if still through floor.
    trail_pending_ts: int = 0
    trail_confirm_ts: int = 0
    trail_confirm_streak: int = 0
    trail_1m_checked_ts: int = 0  # next 1m bar open to evaluate (close = +60s)
    lever: float = 0.0  # 0 = use simulate_6slot lever; set at entry for lever_cb
    max_hold_h: float = 0.0  # 0 = use simulate_6slot max_hold_h; set at entry for max_hold_cb
    sz: float = 0.0  # contracts (0 = unknown / not tracked)
    btc_entry: float = 0.0  # BTC px at entry (for div_exit vs mainstream)
    eth_entry: float = 0.0  # ETH px at entry (divx majors mean)
    sol_entry: float = 0.0  # SOL px at entry (divx majors mean)
    regime: str = ""  # which fill path opened this leg
    hedge_side: str = ""  # last_hedge_flow_side at entry
    btc_day_ret: float | None = None  # majors vs BJ day open at entry
    eth_day_ret: float | None = None
    sol_day_ret: float | None = None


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
    # Optional: ts_ms -> lever for NEW entries (leg stores entry lever).
    lever_cb=None,
    cool: bool = PAST5_COOL_DEFAULT,
    t0: int | None = None,
    t1: int | None = None,
    # Reconcile incremental: skip hour-open fills / path before this ms (seed carries
    # state). Stamps must still include hour_floor(resume_ms). 0/None = full hour.
    resume_ms: int | None = None,
    max_slots: int = MAX_SLOTS,
    tp: float = NO_FIXED_TP_PCT,
    sl: float = SL,
    max_hold_h: int = MAX_HOLD_H,
    # Optional: ts_ms -> max_hold_h for NEW entries (leg stores entry hold).
    # max_hold_h<=0 (and cb off / returns <=0) = time-flat DISABLED (MAX_HOLD_DISABLED_H).
    max_hold_cb=None,
    # BJ 00:00: clear all timed cool / hedge side memory so each day starts like
    # an empty-book day (equity still compounds). Clears: SL/TP/trail inst cool,
    # consec+burst+tp_burst, pullback gates, last_hedge_flow_side.
    # Positions still carry unless flat_all_bj_open/eod_flat. Day melt/sl_cap via flush_day.
    daily_reset_cool: bool = False,
    sl_cool_h: float = 0.0,
    # After SL/liq: block same-inst for the rest of the BJ calendar day (until next 00:00).
    # Overrides timed sl_cool_h for that exit when True.
    sl_cool_bj_day: bool = False,
    tp_reentry: str = "immediate",
    tp_cool_h: float = 0.0,
    # After TP: block same-inst reentry until price retraces pullback_pct from exit
    # (short: bounce up; long: dip down). Used when tp_reentry in {pullback,pb,retrace}.
    tp_pullback_pct: float = 0.0,
    # Escalating same-inst pullback after consecutive TPs (reset on SL/liq).
    # Example [0, 0.01, 0.015]: after 1st TP allow immediate; after 2nd need 1%;
    # after 3rd+ need 1.5%. Empty/None = off (use fixed tp_pullback_pct only).
    # When set, enables pullback gate even if tp_reentry is immediate.
    tp_pullback_ladder: list[float] | tuple[float, ...] | None = None,
    # Rolling TP burst: if >=cap TPs within win_sec, block NEW entries until last_tp+cool_sec.
    # 0 cap = off. Holds keep TP/SL/maxhold.
    tp_burst_cap: int = 0,
    tp_burst_win_sec: float = 0.0,
    tp_burst_cool_sec: float = 0.0,
    # Per-leg trailing stop (px_ret space, + = profit):
    # - before arm: hard SL = trail_sl_init if >0 else sl (早点止损)
    # - after peak_ret >= trail_arm: floor = max(0, peak - max(gap, min_dist))
    # - exit when px_ret <= floor → reason trail; then same-inst cool trail_cool_h
    trail_arm: float = 0.0,  # 0=off
    trail_gap: float = 0.01,
    # Floor buffer at least this far under peak (avoids SL hugging last). 0=use gap only.
    trail_min_dist: float = 0.0,
    trail_sl_init: float = 0.0,  # 0=use normal sl until armed
    trail_cool_h: float = 0.0,
    # First trail touch → wait N sec → if still through floor, exit at then mark px.
    # 0 = immediate trail (legacy). e.g. 1800 = 30m confirm.
    trail_confirm_sec: float = 0.0,
    # After first trail touch: need N consecutive *closed* 1m bars still through
    # floor, then exit at that 1m close. 0=off. e.g. 2 or 3. Overrides time confirm.
    trail_confirm_1m: int = 0,
    # Trail amend once per closed 1m. Peak from that bar's favorable extreme.
    # If the close is already through the new floor, exit at the close.
    # If not, keep the floor. A later bar that touches it fills at the stop
    # price (open if the bar opens through). Single touch and dual touch on a
    # coarse bar (1m, or 5s when that minute has no 1m) both fill the stop
    # price. No 1s drill. False = old 1s path.
    trail_1m_close: bool = True,
    # Two-stage trail: first hit closes half; second hit (after leaving floor zone)
    # closes rest. After half: rejoin only if px_ret recovers to the *peak* at stage1
    # (e.g. long peak 110% → floor 105% half; back to 110% restores half). Full flat →
    # no rejoin. Peak/floor stay until a new favorable extreme.
    trail_split_2: bool = False,
    # Dead-leg cut: after N minutes, if peak_ret never reached cap and mark still
    # underwater → flat. 0 min = off. Cap 0 → use trail_arm (never-armed only).
    # Targets shallow-green-then-die SL path; does not blanket max_hold winners.
    dead_leg_min: float = 0.0,
    dead_leg_peak_cap: float = 0.0,
    # True: only apply dead_leg to long legs (probe; default off = both sides).
    dead_leg_long_only: bool = False,
    # Peak-stall cut (continuous): no new peak for N minutes, peak still < cap,
    # and mark underwater → flat. 0 min = off. Unlike dead_leg clock-from-entry.
    peak_stall_min: float = 0.0,
    peak_stall_cap: float = 0.01,
    # MAE-dominates cut: peak/mae < ratio, hold >= min, underwater. 0 ratio = off.
    mae_dom_ratio: float = 0.0,
    mae_dom_min_hold_min: float = 60.0,
    # Adverse velocity cut: over N minutes, mark ret worsens by >= thr while red → flat.
    # e.g. win=15 thr=0.03 = 15m dump ≥3%. 0 win = off.
    adverse_vel_min: float = 0.0,
    adverse_vel_thr: float = 0.0,
    # Grind cut: N consecutive *closed* 1m closes each worse than prior (long: lower
    # close; short: higher), while mark still red → flat. Captures one-way dump,
    # not "time elapsed + low peak" (dead_leg). 0 bars = off.
    grind_exit_bars: int = 0,
    grind_exit_long_only: bool = False,
    # Soft grind (CT-like): last W closed 1m closes — at least M down-steps and
    # net close drop ≥ thr (long), while mark still red → flat. Allows bounce
    # bars inside the window (unlike consecutive grind). 0 bars = off.
    soft_grind_bars: int = 0,
    soft_grind_min_down: int = 0,
    soft_grind_net: float = 0.0,
    soft_grind_long_only: bool = False,
    # CT-like stuck red: peak_ret still < peak_cap AND mark close ≤ -rc for
    # N consecutive *closed* 1m bars → flat. Catches shallow forever-red dumps
    # that never print 8 lower closes in a row. 0 min = off.
    shallow_stuck_min: float = 0.0,
    shallow_stuck_peak_cap: float = 0.01,
    shallow_stuck_rc: float = 0.01,
    shallow_stuck_long_only: bool = False,
    # CT-shape stack (all AND, long): peak<cap, no-reclaim≥N, stuck rc≤-stuck_rc
    # ≥N, mae≥min_mae, close≤-close_rc, hold≥N, and last-N window downs≥win_down
    # with net close drop≥win_net. 0 min = off.
    ct_shape_min: float = 0.0,
    ct_shape_peak_cap: float = 0.01,
    ct_shape_stuck_rc: float = 0.01,
    ct_shape_close_rc: float = 0.03,
    ct_shape_min_mae: float = 0.03,
    ct_shape_win_down: int = 15,
    ct_shape_win_net: float = 0.01,
    # Precision extras (0=off): last-half-window net drop; max (mae-|rc|) gap
    # (close near wick extreme = grind, not spike-wick).
    ct_shape_net_last: float = 0.0,
    ct_shape_max_mae_gap: float = 0.0,
    # 0=off. Require |close loss| / MAE ≥ this (close near the adverse extreme).
    ct_shape_min_depth: float = 0.0,
    # 0=off. Cap window bounce: long (max close − min low)/entry ≤ thr
    # (kills VANA/TRUMP-style intra-window rebound while still dumping).
    ct_shape_max_bounce: float = 0.0,
    # 0=off. Fire only while hold is still under this many minutes.
    ct_shape_max_hold_min: float = 0.0,
    # 0=off. Fire only after hold has reached this many minutes
    # (h60 omit: require ≥40 so early never-green dumps don't fire).
    ct_shape_min_hold_min: float = 0.0,
    # 0=off. Require peak_ret already reached this floor before fire
    # (still must stay under peak_cap). h60 omit: ≥0.2% failed green.
    ct_shape_min_peak: float = 0.0,
    # Window highs (long) / lows (short) never cross back through entry.
    ct_shape_no_touch: bool = False,
    ct_shape_long_only: bool = True,
    # VIRTUAL-shape flat (long only, default off). At the close of the hour
    # after the entry hour: prior 60m or 90m >= 5% and within 0.5% of that
    # high, first 15m close below entry, peak through 90m still < 3%, best
    # wick after that 15m <= 0.5%, entry-hour body red, and the next hour's
    # close still below the entry-hour close.
    vh_exit: bool = False,
    # Parked-under-early-high flat (long only, default off). At the 1m that
    # closes entry_minute+2h: first-30m high is in [1%, 3%), that high is
    # still the 2h high, close still above entry, giveback from the high
    # ≤ 1%, MAE ≤ 1%, and ETH 1m close over the same window ≥ +1%.
    park2_exit: bool = False,
    # True with park2_exit: drop still-green / giveback≤1% / MAE≤1% (probe only).
    park2_drop3: bool = False,
    # 4h grind flat (long only, default off). At the 1m that closes
    # entry_minute+4h: first-30m high in [1%, 3%) and still that high,
    # ETH 1m close over the window not down, last-hour down steps ≥ 30.
    park4_exit: bool = False,
    # 2h fade flat (long only, default off). Last 1m of the hour after the
    # entry hour: 15m close below entry, peak through that bar in [1%, 3%),
    # best high from minute 15 through that bar still <= -1%, entry-hour
    # body red, and the next hour's close still below the entry-hour close.
    fade3_exit: bool = False,
    # ACT 阴跌→反抽→再阴跌（只多，默认关）。事件触发，无固定决定点：
    # 软峰[1%,2%)首2h；峰后≥4h 且最深≤−2% 且 below−2%≥70根才认反抽
    # （高点回开仓[-1%,+1%)）；反抽后再阴跌≥1h 且红分≥52%；收盘≤起涨×1.002
    # 且 rc≤−2%；未收复峰；峰≥2% 作废。
    act10_exit: bool = False,
    # WIF 死多（只多，默认关）。贴种子两段磨：首小时 MAE≥3%；路径首次
    # MAE≥3% 后再磨≥600m；峰仍 <0.5%；全程 MAE≥6%；当根仍红；从未收复
    # → 当根平。峰≥0.5% 或曾收复作废。设计种子：WIF 2025-01-01。
    wif_exit: bool = False,
    # AAVE 软峰后晚悬崖（只多，默认关）。前2h软峰≥1%且首次摸1%持仓≥8m；
    # 持仓≥4h；峰仍<3%；收盘rc≤−5%仍红；首次rc≤−1%后从未收复开仓价
    # → 当根平。峰≥3%作废。设计种子：AAVE 2025-01-20。
    aave_exit: bool = False,
    # PNUT 早软峰→ease→晚MAE5（只多，默认关）。首2h软峰≥1%且首触1%≤15m；
    # 峰始终<3%；先mae≥3%后收盘曾>−2%；首次mae≥5%时hold≥600且仍红→当根平。
    # 不因回到开仓价作废。设计种子：PNUT 2025-01-13。
    pnut_exit: bool = False,
    # FART 假抬头后直砸（只多，默认关）。峰曾≥0.5%且始终<1%；首60m mae≥2%；
    # mae2 后收盘曾>−1%；mae3 后至开火收盘从未>−1.5%；hold≥60 且 mae≥5%
    # 且 rc≤−5%→当根平。设计种子：FARTCOIN 2025-02-23。
    fart_exit: bool = False,
    # BERA 空浅卡死横磨（默认关）。h60 mae≥3%；峰<0.4%；mae3后hold≥30须soft(rc>−2%)；
    # soft后mae≥4.5%作废；开火前rc≤−3%分钟≤25；90–120须soft；hold≥120且soft后≥30m；
    # 开火 mae∈[3%,4.5)∧rc≤−2%。设计种子：BERA 2025-02-09 short。
    bera_exit: bool = False,
    # CAP 软峰瀑布（只多，默认关）。峰∈[2%,3)；峰后1m收盘曾≥+1%；hold∈[35,65)；
    # mae≥5% 且 rc≤−5%仍红→当根平。峰≥3%作废。设计种子：CAP 2026-10-26。
    cap_exit: bool = False,
    # DOOD 空软峰反转（默认关）。峰∈[1.8%,3) 且首摸1.8%≤15m；峰后 mae≥3%；
    # hold∈[10,40)；mae≥5% 且 rc≤−3%仍红→当根平。峰≥3%作废。
    # 设计种子：DOOD 2026-10-27 short SL。
    dood_exit: bool = False,
    # PLAT 多：隔夜软峰平台→末段断崖 plat4（默认关）。峰∈[1%,2) 且峰时刻≤60m；
    # hold≥360 时 mae 仍<4% 记平台；之后 mae≥4% 且 rc≤−3%仍红→当根平。峰≥2%作废。
    # 设计种子：CAP 2026-10-27 long SL；纸面最优 plat4_m4r3。
    plat_exit: bool = False,
    # AIXBT 空：峰<0.6%；首次收盘逆≥1%在[5,15]m；前60m最大收盘逆≥3.5%；
    # 首次收盘逆≥4.9%落在[80,150]m（禁更早破5%）；破5%前未收复；当根仍红→市价平。
    # 设计种子：AIXBT 2025-01-11 short。默认关。
    aixbt_exit: bool = False,
    # Shallow-peak + deep-MAE cut: peak_ret never reached peak_cap, mae >= thr,
    # mark still red → flat (near-SL shallow-green-then-die). 0 mae thr = off.
    # Unlike dead_leg: no countdown; unlike mae_dom: requires deep MAE absolute.
    shallow_mae_thr: float = 0.0,
    shallow_mae_peak_cap: float = 0.01,
    # True: only apply shallow_mae to long legs (shorts keep trail/SL).
    shallow_mae_long_only: bool = False,
    # ACT 形：峰刚过浅MAE门槛、又没真拉起来，再深回撤。
    # peak ∈ [lo, hi) 且 MAE≥thr 仍红 → 平。thr=0 关。
    soft_peak_mae_thr: float = 0.0,
    soft_peak_mae_lo: float = 0.01,
    soft_peak_mae_hi: float = 0.02,
    soft_peak_mae_long_only: bool = True,
    # AKE exit (0=off). Hour-1 long whose prior 30m open→fill already rose
    # ≥ ake_pre30, still open at ake_fast_min, close still ≤ −ake_fast_close → flat.
    ake_pre30: float = 0.0,
    ake_fast_min: float = 15.0,
    ake_fast_close: float = 0.05,
    entry_window_sec: int = 0,
    # Block NEW entries in the first N seconds of each hour (0=off).
    # e.g. 600 = :00–:10 停开 (整点后前10分钟).
    entry_block_first_sec: int = 0,
    # Block NEW entries in the last N seconds of each hour (0=off).
    # e.g. 600 = :50–:59 停开 (下一整点前10分钟).
    entry_block_last_sec: int = 0,
    # True: last-N is soft like live — allow if still on causal "ticker" TopN
    # (last/open24 proxy). False: hard block (default; historical BT unchanged).
    # Enable only for live↔BT hourly compare.
    entry_block_last_require_live: bool = False,
    near_tp_frac: float = 0.0,
    near_tp_wait_sec: int = 0,
    daily_path: str | Path | None = None,
    # Prefix for day-equity console lines (distinguish ProcessPool variants).
    daily_print_tag: str = "",
    intrabar=None,
    funding: FundingBook | None = None,
    topup_floor: float = 0.0,
    keep_trades: bool = False,
    # Seed already-open legs (live adopt): [{inst, entry, entry_ts, margin, side?, rank_ret?, peak_ret?}]
    seed_open: list[dict] | None = None,
    # Seed cool maps from live (ms epoch until). Keys = inst ids.
    seed_sl_cool_until: dict[str, int] | None = None,
    seed_trail_cool_until: dict[str, int] | None = None,
    # Optional consec / fills gate (ms). 0 = unset.
    seed_consec_sl_cool_until: int = 0,
    seed_fills_ok_after_ms: int = 0,
    # Live↔BT synced: sticky majors_align tight + hedge side from live state.
    # None = unset (engine default False / None). Prevents BT refill while live
    # is day_regime_tight_block (e.g. ETC/LTC only_bt on C).
    seed_day_regime_tight: bool | None = None,
    seed_hedge_flow_side: str | None = None,
    # Live anytime bug (pre-2026-09-24): day_flow side picks board correctly
    # (long→gainers) but ALWAYS enters short. Set True to replay that live path.
    force_entry_short: bool = False,
    # Skip new entries when majors' ret exceeds threshold (0=off).
    # mode: both=BTC&ETH, btc=BTC only, eth=ETH only, either=BTC|ETH
    skip_major_up: float = 0.0,
    skip_major_mode: str = "both",
    # How to measure major "up" (causal):
    #   board_rank = frozen open-Nh board (laggy vs same-day flip; legacy name open24)
    #   day_open = BJ day first 1H open → current hour open/last (preferred for overnight)
    #   open4h = open(now)/open(now-4h)-1
    major_up_ref: str = "board_rank",  # legacy alias: open24
    # If True and skip_major_up>0 / reclaim: when majors already up, flatten open shorts
    # (not only block new shorts). Same ref/mode/thr as skip_major.
    flat_short_on_major_up: bool = False,
    # Extra gate for flattening shorts only: require BTC day_open ret > this
    # (ETH-only / micro either-reclaim will NOT major_flat). 0=off (use majors_up as today).
    # Typical 0.0+eps via >0, or 0.005–0.01. Targets Dec19 fake-reclaim washout of shorts.
    major_flat_min_btc: float = 0.0,
    # True：30 秒轮询也看洗空（标记用已收盘 1 分钟），不只整点。
    # 打板关掉小时内补仓时，洗空原来写在补仓入口里，整点之间不会再看。
    # 整点平仓用这一小时的 1H 开盘，不用这条腿的开仓价。
    major_flat_poll: bool = False,
    # True：侧向已经是 short 时不平空。侧向是 long，或还没写过（None）时仍平空。
    # C/A 基线不会把侧向写成 long，所以这不是「翻成多才平空」。
    # None 只在还没走过 day_flow 时出现；一旦写成 short 就一直跳过。
    major_flat_only_if_flow_long: bool = False,
    # Soft early flat: majors_thr_long(frac * day_flow_btc_thr) → flatten shorts
    # immediately (bypass major_flat_min_btc + flow_long gates). 0=off.
    # Probe 0.5 → A thr1% flats at 0.5%; C thr0.3% flats at 0.15%.
    major_flat_soft_thr_frac: float = 0.0,
    # Soft flat keep_profit: only close underwater shorts (ret<0). Winners trail.
    # Soft05 all-flat killed C jun (−305); A jun +61 — loss-only should keep A gain.
    major_flat_soft_keep_profit: bool = False,
    # ugl_dom: after N long/sl on a dominate-freeze BJ day, stop freeze fills
    # (fall back to thr_no_entry for the rest of the day). 0=off; probe 2.
    freeze_long_sl_day_cap: int = 0,
    # ugl_dom dominate gate. Defaults match gainer_long_dominates (count and
    # amplitude strictly greater). A 涨强多 probe: 1.5× amplitude and count lead ≥2.
    dom_amp_ratio: float = 1.0,
    dom_count_margin: int = 0,
    # True: 双向冻榜（涨强开多 / 跌强开空 / 中间不开）。走 freeze_board_side。
    dom_bidirectional: bool = False,
    # After the first successful freeze-long fill on a dominate day, do not
    # refill that board for the rest of the BJ day. 0/False = keep refilling.
    ugl_dom_one_wave: bool = False,
    # Once this BJ day's mark-to-market is below the day-open equity, stop
    # adding freeze-long fills. Green days keep refilling.
    # ugl_dom_stop_red_frac > 0: only stop after a drawdown of that fraction
    # from the day-open equity (0.04 = down 4%). 0 = any red mark.
    ugl_dom_stop_red: bool = False,
    ugl_dom_stop_red_frac: float = 0.0,
    # After the first freeze-long fill, later refills must still pass the
    # dominate test on the current board. Fills stay on the morning freeze list.
    ugl_dom_recheck: bool = False,
    # At most one successful freeze-long fill batch per clock hour.
    ugl_dom_hour_fill: bool = False,
    # Minimum minutes between successful freeze-long fill batches. 0 = off.
    ugl_dom_fill_gap_min: float = 0.0,
    # After a major_flat event: block NEW shorts for this many hours (0=off).
    # Does not block longs. Anti re-short whipsaw after reclaim wash (Dec19 class).
    major_flat_short_cool_h: float = 0.0,
    # After a *short SL*: arm the same short-entry cool clock as major_flat_short_cool
    # (hours). Targets Jan dump cascades (1/7, 1/21): don't keep opening shorts into
    # the knife across rotating alts. 0=off. Shares major_flat_short_cool_until gate.
    # Note: do NOT gate on majors thr-short — on 1/7 SLs fire while thr not yet true;
    # thr-gated dump cool was a Jan no-op (dailies bit-identical through 1/8).
    short_sl_dump_cool_h: float = 0.0,
    # After short SL: cool new shorts until next BJ midnight (overrides hour clock
    # for that arm). Targets same-day refill cascades (Jan 1/7).
    short_sl_board_cool_bj_day: bool = False,
    # After flattening a *losing short* at BJ open (bj_open_flat_loss): cool new
    # shorts for N hours. Targets Jan overnight→re-short cascades (1/8, 1/21).
    # 0=off. Shares major_flat_short_cool_until gate.
    bj_flat_loss_short_cool_h: float = 0.0,
    # If True: once majors_up triggers in a BJ day, keep blocking NEW shorts
    # until next BJ day (anti-churn when day_open flickers around thr).
    major_up_sticky_day: bool = False,
    # If True: BTC (per skip_major_mode) back above BJ day open (ret>0) →
    # treat as majors_up (停开空). Pair with flat_short_on_major_up to 平空.
    # Independent of skip_major_up thr (thr may stay 0).
    major_reclaim_day_open: bool = False,
    # 历史名字 flip_long。基线（policy=1m + thr_no_entry）实际是：
    # 主流涨过日开、多阈值还没接管时，直接停开并跳过 day_flow。
    # 不写 last_hedge_flow_side=long，也不下多单。侧向翻不成多，开不出多。
    # 会开多的是涨强多 ugl_dom（另写 side=long）。禁止改成写 side=long 去追多。
    major_up_flip_long: bool = False,
    # Exclusive day-up track: "1s"|"ugs"|"ugl"|"ull"|"" .
    # Prefer this over stacking major_up_short_gainers / long_* / thr_no_entry bools.
    # Specs live in okxuai.f_major_up (one module per kind).
    major_up_policy: str = "",
    # 基线旁轨 legacy bools (resolved → one policy; do not set more than one track):
    major_up_short_gainers: bool = False,
    # 旁轨：同上达标后冻涨幅榜并开多（写 side=long，可过 majors_align）。
    major_up_long_gainers: bool = False,
    # 旁轨：同上达标后冻跌幅榜并开多（写 side=long）。
    major_up_long_losers: bool = False,
    # 基线：日开涨达标后 BJ 当日禁开新仓（与 ugs/ugl/ull 互斥；旁轨开仓优先）。
    # Not the same as major_up_flip_long stub — this skips fills entirely.
    major_up_thr_no_entry: bool = False,
    # After the long-thr halt is armed, if majors fall back to the short
    # threshold (≥2/3 at or below −thr), open shorts again. Longs stay off.
    thr_no_entry_short_reopen: bool = False,
    # Skip a new short when the 12h before the rank window rallied at least
    # this much (peak high / first open - 1). 0=off. June 3: JTO +23%, UB +12%.
    short_skip_prior_rally: float = 0.0,
    # After a short div_exit, do not short that coin again the same BJ day.
    short_skip_div_reentry: bool = False,
    # Extra gate for flip-long only (flat-short still uses skip_major_mode):
    # require BTC day_open ret > this. 0=off. Typical 0.005–0.01 to block
    # ETH-only / micro-pierce fake reclaim into dump days (Dec19 class).
    major_flip_long_min_btc: float = 0.0,
    # If True (with reclaim): after majors were up today, if they lose day_open
    # (not majors_up), flatten open longs. Targets CPI fake-reclaim whipsaws;
    # true trend days that hold above day_open keep longs.
    major_reclaim_lost_flat_long: bool = False,
    # How to detect "lost" after reclaim hit today:
    #   gate = not majors_up_now (same mode as skip_major_mode; either→need BOTH down)
    #   btc = BTC ret vs day_open <= thr (skip_major_up, usually 0)
    #   either_leg = BTC<=thr OR ETH<=thr (more aggressive exit)
    major_reclaim_lost_mode: str = "gate",
    # After majors day-open ret peaks >= arm, if it fades by gap from that peak,
    # flatten open longs (CPI spike-dump). Tracks BTC (or either/both) vs BJ day open.
    major_peak_fade_flat_long: bool = False,
    major_peak_fade_arm: float = 0.01,
    major_peak_fade_gap: float = 0.015,
    # btc | either | both — which major(s) set the peak / fade check
    major_peak_fade_mode: str = "btc",
    # After fade fires: sticky short for rest of BJ day (block flip-long / long fills).
    major_peak_fade_force_short: bool = False,
    # Reclaim (flat-short + flip-long) only after majors stay above thr for N hours
    # (completed hours with majors_up). 0=off (immediate reclaim as today).
    major_reclaim_hold_h: float = 0.0,
    # Bounce guard: BTC 抬低点 + 收回日开, AND (多数空单浮亏 OR open24 不再恶化) → 平空.
    # Sticky: block new shorts rest of BJ day when armed.
    flat_short_bounce_guard: bool = False,
    bounce_guard_btc_min: float = 0.0,  # BTC ret vs BJ day open must be > this
    bounce_guard_need_hl: bool = True,  # last completed 1H low > prior 1H low
    bounce_guard_loss_frac: float = 0.5,  # fraction of open shorts with float px_ret < 0
    bounce_guard_or_open24_improve: bool = True,  # OR majority open24 > entry rank_ret
    # If >0: also require mean float px_ret of open shorts <= -this (deeper bag).
    bounce_guard_min_avg_loss: float = 0.0,
    bounce_guard_sticky: bool = True,
    # Entry-only: if BTC ret vs BJ day open > thr, skip NEW shorts (no flatten).
    # Softer/earlier than reclaim flat; stops topping into a rising session.
    # 0=off. Typical research: 0.003–0.005 with reclaim flat still at 0.015.
    skip_short_btc_day_ret: float = 0.0,
    # Entry-only sticky: after BJ first 1H closes, if that bar's close/open-1 > thr,
    # block NEW shorts for the rest of the BJ day (even if BTC later pulls back).
    # 0=off. Jun26 probe: 0.01 catches 6/6 H1=+1.6% wash class.
    skip_short_after_btc_h1_thr: float = 0.0,
    # Block NEW shorts while BJ clock hour < this (0=off).
    # e.g. 6 = 00:00–05:59 不开空（专治 9/18、10/5 早盘空）。
    block_short_before_bj_hour: int = 0,
    # If True: at first hour of each BJ day, flatten shorts carried overnight
    # (before day_open ret can build). Targets 9/17→9/18 style bags.
    flat_shorts_bj_open: bool = False,
    # If True: at first hour of each BJ day, flatten ALL legs (持仓不过夜).
    # Overrides flat_shorts_bj_open when both set.
    flat_all_bj_open: bool = False,
    # If True (and not flat_all): at BJ day open, flatten only *underwater* legs
    # (px_ret < 0); winning overnight legs keep. 隔夜平亏损单.
    flat_loss_bj_open: bool = False,
    # Cross-day carry: keep overnight through first BJ 1H; at that bar close,
    # flatten if close not better than open (long c>o / short c<o). Overrides
    # flat_loss_bj_open when both set.
    flat_bj_carry_1h: bool = False,
    # Probe: when carry on, only flatten shorts (keep overnight longs).
    flat_bj_carry_short_only: bool = False,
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
    # 第一笔止损立刻平掉同向还亏着的仓。不禁后面开新单。
    sl_sibling_flat: bool = False,
    # Daily loss melt: mtm drawdown >= frac from BJ **intraday peak** -> no new entries
    daily_loss_frac: float = 0.0,
    # True: melted until BJ 0:00; False: resume same day when mtm recovers above melt line
    daily_loss_cross_day: bool = True,
    # On melt trigger: block=new entries only; half_flat=close worst half then block; full_flat=flat all
    daily_loss_on_trigger: str = "block",
    # BJ calendar day: stop new entries after this many SL exits (0=off); resets at 0:00
    daily_sl_cap: int = 0,
    # If True: when day_sl_count first hits daily_sl_cap, also flatten residual open legs.
    daily_sl_flat: bool = False,
    # Soft: after this many BJ-day SL exits, new-entry margin *= mult (0=off); holds unchanged
    daily_sl_soft_cap: int = 0,
    daily_sl_soft_mult: float = 0.5,
    # Skip entry if (entry_px - low24)/low24 > threshold (0=off). low24=min 1H low over prior 24h.
    max_bounce_from_low24: float = 0.0,
    # Skip NEW shorts if prior 24 completed 1H bars saw a path rally ≥ thr
    # (some bar high ≥ earlier min_low * (1+thr), or intra-bar (high-low)/low ≥ thr). 0=off.
    # Filtered at pick_targets like deny/max_abs：不占 TopN 坑，榜单自动顺延。
    skip_if_up_move_24h: float = 0.0,
    # Skip NEW longs if prior 24 completed 1H bars saw a path dump ≥ thr (symmetric). 0=off.
    skip_if_down_move_24h: float = 0.0,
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
    # Skip entry if (high over prior 6H − open)/high >= thr (0=off). Basic anti-chase.
    skip_dd_6h: float = 0.0,
    # Long-only override for skip_dd_6h. None = same as skip_dd_6h; 0 = off for longs
    # (shorts still use skip_dd_6h). Probe: multi-side dd6 cut long winners.
    skip_dd_6h_long: float | None = None,
    # Short board: raw open-Nh TopN must each be ≤ -min_abs_ret or skip all entries.
    require_top_n_all_abs: bool = False,
    # Range regime: per-side slot cap (0 = max_slots//2). Bull/bear still use full max_slots.
    trend_range_side_cap: int = 0,
    # On BJ-day regime change: flatten all open legs at first hour of new day.
    trend_flip_flat: bool = False,
    # Bull regime action when trend_dir: long | block | short | half | mix
    # half = long with max_slots//2; mix = short+long half each (range-like).
    trend_bull_mode: str = "long",
    # Range regime when trend_dir: mix (default half/half) | short | long | block
    trend_range_mode: str = "mix",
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
    # Day-flow side (prior BJ-day BTC/ETH close/close), independent of MA regime:
    #   off | block_short_up | flip_long_up | block_both_up | short_if_down
    #   | short_if_both_down | short_if_hour_or_down
    #   | long_losers_up | long_losers_both_up
    # block_short_up: prior BTC>thr → no new shorts
    # flip_long_up: prior BTC>thr → long 涨幅榜; else short 跌幅榜
    # long_losers_up: prior BTC>thr → long 跌幅冻榜; else short 跌幅榜
    # long_losers_both_up: prior BTC&ETH both>thr → long 跌幅冻榜; else short
    # block_both_up: prior BTC&ETH both>thr → no new shorts
    # short_if_down: only short when prior BTC < -thr (else no new entries)
    # short_if_hour_or_down: only short when prior completed 1H BTC or ETH close<open
    # hour_red_short_or_green_long_losers: prior hour BTC/ETH red→short;
    #   else if either green→long 跌幅榜; else flat
    # both_sides: short 跌幅榜 + long 涨幅榜，按 |open24| 强弱抢总仓（不固定多空各半）
    # both_sides_hour: 同上，但上一根小时红/绿给偏好侧加分（仍无硬分仓）
    #   | hour_board_count | hour_board_count_keep | hour_btc_ret
    #   | flip_sticky_band | flip_day_and_hour
    # flip_sticky_band: prior BTC>thr→long; BTC<-thr→short; else keep last side
    # flip_day_and_hour: prior day BTC>thr AND prior hour BTC green→long; else short
    # hedge_day_open: same-day BTC vs BJ open >+thr→long / <-thr→short / else sticky;
    #   BJ day cut resets side to short. Opposite legs kept (free slots = crude hedge).
    # hedge_day_open_prior: same, but in-band falls back to prior-day flip_long_up
    # hedge_split_day_open: until |BTC vs BJ open|>thr → long+short half slots each;
    #   after first breach → sticky single side for rest of BJ day (opp kept, no new opp).
    # hedge_split_day_open_flat: same, but on lock flatten opposite legs once.
    # hedge_band_day_open: BJ day-open BTC band state machine (soft/hard thr):
    #   S0 short → ≥soft: S1 open long + reclaim underwater shorts;
    #   ≥hard: S2 flat all shorts; flip short only at ≤−soft (sticky ≈ hedge).
    #   BJ 00 reset S0. (Not soft-fade exit — that chopped green days.)
    # hedge_band_day_open_hs: same, but once S2, ignore soft drop-back until BJ day cut
    #   (hard confirmation sticky — general anti-whipsaw, not calendar lock).
    # hedge_band_day_open_hy: S1 exits only below soft-0.2%; S2 exits only below day-open (0%).
    # hedge_band_day_open_fl: soft enter also if from day-low >=1% AND open_ret>=0 (OR day-open soft).
    # hedge_band_day_open_flhs: _fl + hard sticky (_hs).
    # hedge_band_day_open_wt: S0=wait (no entries) until |day-open|>=soft → long/short;
    #   SS=confirmed short (sticky until long soft). _wths/+flwt/+flwths combine hs/fl.
    day_flow_mode: str = "off",
    # Threshold for day_flow up/down tests (e.g. 0.005 = 0.5%).
    day_flow_btc_thr: float = 0.0,
    # Optional separate |thr| for short side on hedge_day_open*.
    # 0 → use day_flow_btc_thr for both sides (symmetric).
    day_flow_btc_thr_short: float = 0.0,
    # hedge_day_open: while side is still short but majors vs BJ open are already
    # green (0 < ret < long thr), do not add new shorts. Red tape still shorts.
    # Does not flatten open legs.
    skip_short_while_majors_green: bool = False,
    # Hard thr for hedge_band_day_open (e.g. 0.01). 0 → 2× soft thr.
    day_flow_btc_hard_thr: float = 0.0,
    # From-day-low thr for *_fl band modes (0 → 0.01 when mode has _fl).
    day_flow_from_low_thr: float = 0.0,
    # Divergence vs BTC since entry (0=off): thesis is BTC-side; if coin lags
    # mainstream by >thr, flat. edge = side_sign*(coin_raw - btc_raw); close if edge < -thr.
    # long: coin underperforms BTC; short: coin outperforms BTC (fails to follow down).
    div_exit_thr: float = 0.0,
    # Only arm when BTC has moved with the trade by at least this (0=any BTC move).
    # long needs btc_raw>=min; short needs btc_raw<=-min.
    div_exit_min_btc: float = 0.0,
    # Min seconds after entry before div_exit can fire (noise guard).
    div_exit_min_hold_sec: float = 0.0,
    # Same-inst cool after div_exit (hours); uses sl_cool gate.
    div_cool_h: float = 0.0,
    # If True: never flat a still-green leg via div_exit (px_ret>=0). Only cut
    # underwater divergence — avoids chopping winners on green days.
    div_exit_keep_profit: bool = False,
    # Probe: div_exit only when majors disagree with the leg. Same-direction
    # lag is left to catch up. On a loose day, a leg against the confirmed
    # side is still judged. Default False keeps the ledger gate (majors with
    # the leg, loose day skips the whole pass).
    div_exit_against: bool = False,
    # Probe: flat when the 2h majors move AND the coin's own 2h move are both
    # against the leg by at least this (0=off). No extra lead-over-majors gap.
    # Loose day: the leg is against the confirmed side and the coin's own 2h
    # move is against it by this much. Default 0 keeps the ledger.
    div_exit_adverse_thr: float = 0.0,
    # Entry gate (0=off): skip NEW entries already lagging majors vs BJ day-open by >thr
    # (same edge formula as div_exit). Thesis: only open coins already following mainstream.
    div_entry_thr: float = 0.0,
    # Anti-chase (0=off): skip if coin already leads majors by >this (edge > +max_lead).
    # Long: 不追已经大幅强于主流的; short: 不追已经大幅弱于主流的超跌(对称用 edge).
    div_entry_max_lead: float = 0.0,
    # Short-window hours for divx 跟/不跟 (entry+exit). >0: use ret over last N hours
    # vs majors (not BJ day-open / not full since-entry path). 0 = legacy day/since-entry.
    div_lookback_h: float = 0.0,
    # Day PnL regime (账户当日收益, not BTC):
    #   default LOOSE (豪放: wide trail + divx off) until day MTM ret <= -red_thr;
    #   then TIGHT (base trail + divx). Sticky until recover above -recover_thr.
    #   Avoids 00:00 open noise flipping at snap±ε.
    day_pnl_regime: bool = False,
    # Loose trail when day loose (0 = keep base trail_arm/gap).
    day_green_trail_arm: float = 0.0,
    day_green_trail_gap: float = 0.0,
    # Tighten only when (mtm/snap - 1) <= -this (e.g. 0.015 = 当日亏1.5%). 0 → legacy ≥snap.
    day_regime_red_thr: float = 0.0,
    # Once tight, loosen when day ret >= -this (0 → half of red_thr). Hysteresis.
    day_regime_recover_thr: float = 0.0,
    # majors_align only. 1 = legacy (豪放与侧向同一条线，半阈与全阈之间会来回翻).
    # >1：日初先收紧；主流日开达到侧向阈×该倍数才豪放，跌回侧向阈才收回。
    day_loose_thr_mult: float = 1.0,
    # 移动止损单独看账户当日：还没亏到 1% 用宽档，亏过 1% 改紧档，回到 -0.5% 再放宽。不挡开仓。
    trail_wide_if_acct_green: bool = False,
    # Regime anchor:
    #   acct = account day MTM (legacy; often late)
    #   majors_align = loose only when majors day-open confirms current hedge side
    day_regime_anchor: str = "acct",
    # If True with day_pnl_regime: when tight, also block NEW entries (不止收紧 trail).
    day_regime_tight_block_entry: bool = False,
    # If True with day_pnl_regime: keep divx / entry-div filters even on loose days
    # (default: loose turns divx off to let winners run — can leave wrong legs).
    div_keep_when_loose: bool = False,
    # Mainstream thr fixed both (≥2 of BTC/ETH/SOL); avg/btc removed.
    # Composite divx still uses mean of available majors.
    # Arg kept for call-site compat; ignored.
    majors_ref: str = "both",
    # Optional finer track when set (= 基线1s):
    #   - 现价（日涨跌/divx/盯市）强制 1s last；缺则 HTTP 短窗拉 1s，禁止回落 1H/1m
    #   - BJ day_open 锚也走 1s（日切后前几分钟首根 1s open）
    # None = 基线1H：主流日涨跌 + divx **只看 1H maps**。
    # Trading board / TP·SL 下钻仍用 maps 1H + IntraBar cascade（与判定轨分离）。
    # 开仓成交价小时内仍强制 1s（entry_px）。
    majors_maps: dict | None = None,
    # Probe: restore ac24fill-era mid-hour mark/majors/divx (fill_px→1m or prior 1H
    # close). Entry mid-hour stays 1s (not legacy fill_px). IntraBar dual-touch
    # still forbids 1H_fallback (force HTTP).
    legacy_ac24_px: bool = False,
    # Bar step ms when scanning majors_maps for BJ day first open (legacy 1m maps).
    # Fine track day_open 改走 1s 短窗，不再扫 maps。
    majors_maps_bar_ms: int = 60_000,
    # If False with wait+band: SS state flats longs but does NOT open shorts
    # (conflict/weak-down days stay flat instead of bleeding shorts).
    band_ss_allow_short: bool = True,
    # If True: only open longs in S2 (hard thr). S1 = watch / no new longs
    # (cuts Nov19-style soft false-dawn longs).
    band_long_hard_only: bool = False,
    # If >0: after a completed BJ day with day_ret <= -thr, block NEW entries
    # the next BJ day (anti death-spiral after -10%~ days).
    post_red_cool_ret: float = 0.0,
    # If >0 with hedge_day_open*: when preferred side flips, flatten oldest
    # *underwater* opposite-side legs until this many free slots exist (winners kept).
    hedge_flip_free_slots: int = 0,
    # If True: on the same side flip, flatten every underwater opposite leg
    # (winners stay). Does not wait for the book to be full.
    hedge_flip_flat_all_losers: bool = False,
    # False: only hour-open new entries (no mid-hour / post-TP refill). Exits still poll.
    allow_mid_refill: bool = True,
    # If True: skip NEW shorts unless open24 worsened vs prior hour (仍在砸).
    short_still_worsening: bool = False,
    # If True: per-inst gate on last 2 completed 1H closes —
    #   short: close(h-1) < close(h-2) < close(h-3)  (连续走低才开空)
    #   long:  close(h-1) > close(h-2) > close(h-3)  (连续走高才开多)
    entry_prior_2h_trend: bool = False,
    # If >0: skip entry when coin lags BTC over last N minutes by more than thr
    # (long: ret-btc < -thr; short: btc-ret < -thr). 顺延下一只。0=off.
    entry_btc_lag_skip: float = 0.0,
    # Lookback minutes for entry_btc_lag_skip (default 5).
    entry_btc_lag_min: int = 5,
    # If True: entry_btc_lag_skip only applies to long entries (短窗多侧确认探针).
    entry_btc_lag_long_only: bool = False,
    # Skip if last completed 1H already moved WITH the side beyond thr (chase).
    # long: prior o→c > thr; short: prior o→c < -thr. 0=off. Probe-only default.
    entry_skip_prior1h_ext: float = 0.0,
    # If True with entry_skip_prior1h_ext>0: only skip shorts (keep long chase).
    entry_skip_prior1h_ext_short_only: bool = False,
    # Full book + frac legs underwater → flatten all, block until next BJ day (0=off).
    fullbook_loss_frac: float = 0.0,
    fullbook_loss_flat: bool = True,
    # Condition must hold this many hours (BT); 0 = immediate. Live uses hold_sec.
    fullbook_loss_hold_h: float = 1.0,
    # Rank lookback hours for open(ts)/open(ts-Nh); recommend A/C uses 6.
    board_rank_h: int = 24,
    # Peak-equity drawdown circuit: mtm <= peak*(1-frac) → block (0=off).
    peak_dd_frac: float = 0.0,
    # Flatten open legs once when first entering peak-dd state.
    peak_dd_flat: bool = True,
    # Day profit lock: when (mtm/day_open-1) >= frac, stop NEW entries (0=off).
    # Stay blocked if mtm dips below lock_eq; unlock after dip when mtm recovers to lock_eq
    # via remaining positions (no new entries). Resets each BJ day.
    profit_lock_frac: float = 0.0,
    # Dual trend: off | eth | and | or  (eth=只用ETH; and/or=BTC+ETH合约定势)
    trend_dual: str = "off",
    # Probe: 原计划开 A 多/空时，保证金对半分，同币再开反向腿（多↔空）。
    # open_legs 键改为 inst::side；占 2 个仓位槽。关=现网行为不变。
    entry_dual_opposite: bool = False,
    # Stop stamp loop when ruined: mtm < MIN_EQ and/or max DD >= stop_at_max_dd.
    # Default stop_at_max_dd=80 (percent). 0 = DD stop off. Open legs do not block stop.
    stop_at_min_eq: bool = False,
    stop_at_max_dd: float | None = None,
    # Board refresh: "hour" = freeze open-Nh at hour open (default BT);
    # "1m" = mid-hour re-rank by last closed 1m close / close(t-24h) (needs px_1m).
    # Hour-open fills still use frozen open-Nh so both modes match at :00.
    board_refresh: str = "hour",
    # inst -> {1m_ts_ms: close} covering [window-24h, window_end]; required for board_refresh=1m
    px_1m: dict[str, dict[int, float]] | None = None,
    # Mid-hour poll grid spacing (live poll_sec). Default 30.
    poll_sec: float = 30.0,
    # After TP/SL/flat: block new entries until t_hit + this many seconds.
    # None = legacy (same as poll_sec). 0 = no wait (D/A baseline 2026-10-11).
    entry_refill_wait_sec: float | None = None,
    # True: force-close leftover legs at window end (legacy). False: keep open;
    # equity_end / last-day flush use MTM (unrealized counted) — day-window reports.
    eod_flat: bool = True,
    # Skip newly listed swaps until age >= days (顺延不占 TopN); 0=off.
    # list_times: instId → listTime ms; if None and days>0, load universe_all_usdt_swap.json.
    min_list_age_days: float = 0.0,
    list_times: dict[str, int] | None = None,
    # Exit fill vs trigger. None → market SLIP (live slOrdPx=-1).
    # Pass 0 / BT_EXIT_SLIP=0 for limit-at-trigger studies.
    exit_slip: float | None = None,
    # SL PnL book as this fraction of margin (0=use trigger px_ret). Default 0.50:
    # trigger sl=10% ≈ 50% margin @5x; add exit_slip separately for market slip.
    sl_book_margin: float | None = None,
    # Optional hour_ts -> {rets, vols} override (live ticker freeze inject for parity).
    board_override: dict[int, dict] | None = None,
    # 同向先开 1 笔。这笔还亏着不加仓；这笔止损则本小时同向不再开。有一笔不亏才补满。
    wave_probe: bool = False,
    # 跳过榜上最极端的前 N 只，后面的照常补满。0=关。
    skip_board_head: int = 0,
    # 只拿榜上前 N 名（1 起算，含被 head skip 的名次）。0=关。例 3 + skip_head1 → 只开原榜 2–3。
    max_board_pick_rank: int = 0,
    # 空：上一根已收盘 1H open→close 与开仓方向相反则顺延。
    skip_short_prior1h_against: bool = False,
    # 多：还须出现在 rank_h 冻榜的 TopN（挡 6H 极端但短窗不跟）。0=关。
    long_require_rank_h: int = 0,
    long_require_top_n: int = 5,
    # 每次轮询最多新开几笔。0=一次补满空位。
    max_new_per_poll: int = 0,
    # 只限制整点那一下新开几笔。0=关。之后的 30 秒轮询照常补。
    max_new_at_open: int = 0,
    # 只在整点那一下跳过最极端的一只。30 秒后的补仓可以拿。
    skip_head_at_open: bool = False,
    # 只跳过排第 N 的那一只（1 起算）。0=关。
    skip_board_nth: int = 0,
    # 还没有同向盈利仓时，先不拿最极端的一只；有一笔不亏之后可以拿。
    defer_board_head: bool = False,
    # 整点那一下先不开。从之后的 30 秒轮询才开始拿。
    skip_entry_at_open: bool = False,
    # 整点开仓之后，再过这么多秒才允许补仓。0=30 秒轮询照常补。
    open_refill_delay_sec: int = 0,
    # A 变体 bj01_rev：仅 BJ 0点/1点开仓；每波最多 N 仓。
    # 开仓预算 = 当时账户剩余可用权益（mtm−已锁保证金）×EQUITY_FRAC，不预先 0/1 对半分。
    # 已有持仓占几仓就少开几仓（n_new = max(0, wave_n - n_open)）。
    # 不算冻榜；涨幅榜开多 / 跌幅榜开空；哪边可开池更强开哪边。
    # 多：大跌后近1H开始涨；空：大涨后近1H开始跌（同向确认）。
    # bj01_wave_frac 保留兼容，开仓路径不再用（不预分仓）。
    bj01_rev_entry: bool = False,
    bj01_entry_hours: tuple[int, ...] | list[int] | None = None,
    bj01_wave_n: int = 3,
    bj01_wave_frac: float = 0.5,
    # >0：本波最多新开这么多只，总仓位仍看 max_slots（已持仓不从这只数里扣）。
    # 0：旧式 n_cap = wave_n − 已持仓（D）。
    bj01_new_per_wave: int = 0,
    # A：每仓固定 (剩余权益+已锁保证金)×frac/max_slots。0=关（D 仍按本波剩余权益均摊）。
    fixed_slot_frac: float = 0.0,
    # 探针：风险仓上限。交易仓目标 = seed + frac×(总资产−seed)；超额进保险柜，
    # 亏了只补到目标。0=关（全复利）。seed≤0 时用 eq0。
    risk_sleeve_frac: float = 0.0,
    risk_sleeve_seed: float = 0.0,
    # 探针：0 点每仓 = 权益×0.9/2/本波只数；1 点每仓 = 未占用权益×0.9/本波只数。默认关。
    bj01_size_half0: bool = False,
    # 探针：对齐实盘 bj01 分仓 — wave=free×0.9，每腿 wave/n_plan；
    # 某腿 try_enter 滤掉也不把份额重分给同侧幸存者（禁止空侧 2/3 砸到只成交的 1 只）。
    bj01_live_size: bool = False,
    bj01_min_abs_ret: float = 0.02,
    # 探针：冻榜候选还须 |ticker≈open24| ≥ 该阈（open(H)/open(H-24h)-1）。0=关。
    # 与 bj01_min_abs_ret（open-Nh 振幅）独立；例 0.10 = 24H 涨跌幅至少 10%。
    bj01_ticker_24h_min_abs: float = 0.0,
    bj01_turn_thr: float = 0.0,
    bj01_dom_amp_ratio: float = 1.0,
    bj01_scan_n: int = 80,
    # True: dominate side may pad from other-pool gate passes. False: only primary pool.
    bj01_pad_other: bool = True,
    # True: same board pick, flip side — 涨榜开空 / 跌榜开多（A vs D）。
    bj01_invert_entry: bool = False,
    # True: skip_board_head only on long pool (short still takes extreme).
    bj01_skip_head_long_only: bool = False,
    # True: if a long is adverse-flat in BJ H0 (before that day's 01:00) —
    # div_exit / bj_carry_1h_flat / sl — skip the entire H1 bj01 wave.
    # (Was div-only; carry overnight wash at 00:59 also counts.)
    bj01_skip_h1_after_h0_long_div: bool = False,
    # 0 = 台账时钟：禁的是 1 点。N = 禁点顺延 N 小时（探针 2 → 禁 3 点）。默认 0。
    bj01_clock_shift_h: int = 0,
    # None = 隔夜审查跟 clock_shift（0 时审北京日 0 点那根）。
    # 0 = 禁点顺延时，隔夜仍审北京日 0 点那根。
    bj01_carry_shift_h: int | None = None,
    # 0 = 日切/冷却清零/日盈亏/日开盘仍按北京日历 0 点。
    # N = 会话日边界顺延 N 小时（12 = 北京 12 点切日 ≈ 美国 0 点）。默认 0。
    bj_day_shift_h: int = 0,
    # 探针/规定：bj01 下单是否再 skip_board_head（True=双跳头正式规定）。
    # D 打板基线 skip_board_head=0 → 默认 False；裸调用勿误双跳。
    bj01_enter_head_skip: bool = False,
    # 探针：开仓时丢掉 |榜振幅|≥该阈的币；0=关。组池/定边仍按 skip_board_head。
    bj01_entry_skip_abs_ret: float = 0.0,
    # 探针：空侧 |榜振幅| 下限（多仍用 bj01_min_abs_ret）。0=与多同门槛。定边后下单滤。
    bj01_short_min_abs_ret: float = 0.0,
    # 探针：多侧 |榜振幅| 上限（空不限）。0=关。定边后下单滤，顺延下一名。
    bj01_long_max_abs_ret: float = 0.0,
    # 探针：不定边(mix)时政策。""=合池多空；no_long=只拿空；skip=整波不开。
    bj01_mix_policy: str = "",
    # 探针：替代盲双跳。""=关；skip_mild_thin=下单名单踢薄成交+温和ar；
    # size_thin=薄成交头仓位×bj01_thin_size_mult（定边仍用全池）。
    bj01_thin_mode: str = "",
    bj01_thin_vol_pct: float = 0.5,
    bj01_mild_ar: float = 0.10,
    bj01_thin_size_mult: float = 0.5,
    # True: append each bj01 wave pick snapshot to result["bj01_pick_log"] (候选名单重评).
    bj01_log_picks: bool = False,
    # A hourly: first dominate side of BJ day sticks; later hours refill that side.
    # Cleared on BJ day cut, or when majors thr against the sticky side.
    bj01_day_side_sticky: bool = False,
    # A hourly: when thin_cut_unreliable, skip apply_skip_mild_thin (log only).
    bj01_thin_skip_when_unreliable: bool = False,
    # A hourly: long wash (div/sl/shallow_mae/carry/liq) → skip long new entries next hour.
    bj01_next_hour_cool_after_long_wash: bool = False,
    # 定边后只拿 pool_rank<=N（0-based）。-1=关；1=只开 r0+r1，第三席不硬凑。
    bj01_max_pool_rank: int = -1,
    # 开仓须 score/sum(top5) >= thr；0=关。次级刀探针常用 0.15。
    bj01_min_score_share5: float = 0.0,
    # 对账：{"YYYY-MM-DD:H": ts_ms} 把该波打板从整点挪到该时刻（榜仍冻整点）。
    # 空=正式路径整点开。月表/选参不要传。
    bj01_wave_at_ms: dict | None = None,
    # 探针：每波在整点后再等 N 秒才开（榜仍冻该小时开盘）。0=整点。实盘冻榜常约数分钟。
    bj01_wave_delay_sec: float = 0.0,
    # 探针：等到开仓时刻用已收盘 1m last / 整点 open-Nh 重算涨跌幅榜（Top250 成交额仍冻整点）。
    bj01_rerank_last: bool = False,
    # True=组池踢 sl/tp/trail 冷却币（现网 BT/台账）。False=冷却币仍参与 mix 排名，
    # 下单时 try_enter 再跳过（对齐实盘打板）。
    bj01_pool_skip_blocked: bool = True,
) -> dict:
    if t0 is not None:
        stamps = [t for t in stamps if t >= t0]
    if t1 is not None:
        stamps = [t for t in stamps if t < t1]
    if not stamps:
        return {}
    resume_v = max(0, int(resume_ms or 0))

    poll_ms = int(float(poll_sec or 0) * 1000)
    if poll_ms <= 0:
        poll_ms = int(POLL_MS)
    # Post-exit entry gate (t_hit+N). Independent of poll grid.
    if entry_refill_wait_sec is None:
        refill_wait_ms = int(poll_ms)
    else:
        refill_wait_ms = max(0, int(float(entry_refill_wait_sec) * 1000))

    eq = float(eq0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    blew = False
    blew_day = None
    stopped_min_eq = False
    stopped_min_eq_day: str | None = None
    stopped_max_dd = False
    stopped_max_dd_day: str | None = None
    stop_min_eq_on = bool(stop_at_min_eq)
    if stop_at_max_dd is None:
        # Default ruin DD stop only when min-eq early-stop is already on.
        if stop_min_eq_on:
            try:
                stop_dd_pct = float(getattr(bt, "STOP_MAX_DD", 80.0) or 0.0)
            except Exception:
                stop_dd_pct = 80.0
        else:
            stop_dd_pct = 0.0
    else:
        stop_dd_pct = float(stop_at_max_dd or 0.0)
    if stop_dd_pct < 0:
        stop_dd_pct = 0.0
    min_eq_stop = float(getattr(bt, "MIN_EQ", 200.0) or 200.0)
    open_legs: dict[str, Leg6] = {}
    entry_trace: list[dict] | None = (
        [] if str(os.environ.get("BT_ENTRY_TRACE_DAY") or "").strip() else None
    )
    # inst -> (exit_ts, exit_px, exit_1m_close): mid-bar refill must not use pre-move 1m close
    recent_exit_px: dict[str, tuple[int, float, float]] = {}
    for s in list(seed_open or []):
        if not isinstance(s, dict):
            continue
        inst = str(s.get("inst") or s.get("inst_id") or "").strip()
        if not inst:
            continue
        try:
            entry = float(s.get("entry") or s.get("entry_px") or s.get("o") or 0)
            entry_ts = int(s.get("entry_ts") or s.get("opened_ts") or 0)
            margin = float(s.get("margin") or s.get("imr") or 0)
        except Exception:
            continue
        if entry <= 0 or entry_ts <= 0 or margin <= 0:
            continue
        side = str(s.get("side") or "short").strip().lower()
        if side not in {"long", "short"}:
            side = "short"
        try:
            rank_ret = float(s.get("rank_ret") or 0)
        except Exception:
            rank_ret = 0.0
        try:
            peak_ret = float(s.get("peak_ret") or 0)
        except Exception:
            peak_ret = 0.0
        if peak_ret < 0:
            peak_ret = 0.0
        try:
            sz = float(s.get("sz") or s.get("pos") or 0)
        except Exception:
            sz = 0.0
        if sz < 0:
            sz = 0.0
        try:
            btc_e = float(s.get("btc_entry") or s.get("btc_entry_px") or 0)
        except Exception:
            btc_e = 0.0
        if btc_e < 0:
            btc_e = 0.0
        try:
            eth_e = float(s.get("eth_entry") or s.get("eth_entry_px") or 0)
        except Exception:
            eth_e = 0.0
        if eth_e < 0:
            eth_e = 0.0
        open_legs[inst] = Leg6(
            inst=inst,
            entry_ts=entry_ts,
            o=entry,
            margin=margin,
            rank_ret=rank_ret,
            side=side,
            peak_ret=peak_ret,
            peak_ts=int(entry_ts),
            sz=sz,
            btc_entry=btc_e,
            eth_entry=eth_e,
        )
    sl_hist: list[float] = []
    sl_cool_until: dict[str, int] = {
        str(k): int(v)
        for k, v in dict(seed_sl_cool_until or {}).items()
        if str(k).strip() and int(v or 0) > 0
    }
    tp_block_until: dict[str, int] = {}
    tp_pullback_px: dict[str, float] = {}
    tp_pullback_need: dict[str, float] = {}
    tp_consec_streak: dict[str, int] = {}
    n_enter = n_exit = n_tp = n_sl = n_maxhold = n_skip_cool = 0
    n_skip_sl_cool = 0
    n_skip_tp_reentry = 0
    n_skip_burst = 0
    n_skip_consec = 0
    n_skip_tp_burst = 0
    burst_cool_until = 0
    consec_cool_until = int(seed_consec_sl_cool_until or 0)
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
    trail_arm_v = max(0.0, float(trail_arm or 0.0))
    trail_gap_v = max(0.0, float(trail_gap or 0.0))
    trail_min_dist_v = max(0.0, float(trail_min_dist or 0.0))
    trail_eff_gap_v = max(trail_gap_v, trail_min_dist_v)
    trail_sl_init_v = max(0.0, float(trail_sl_init or 0.0))
    trail_split_2_v = bool(trail_split_2)
    dead_leg_min_v = max(0.0, float(dead_leg_min or 0.0))
    dead_leg_ms = int(dead_leg_min_v * 60_000) if dead_leg_min_v > 0 else 0
    dead_leg_peak_cap_v = max(0.0, float(dead_leg_peak_cap or 0.0))
    if dead_leg_ms > 0 and dead_leg_peak_cap_v <= 0:
        dead_leg_peak_cap_v = float(trail_arm_v) if trail_arm_v > 0 else 0.03
    dead_leg_long_only_v = bool(dead_leg_long_only)
    n_dead_leg = 0
    peak_stall_min_v = max(0.0, float(peak_stall_min or 0.0))
    peak_stall_ms = int(peak_stall_min_v * 60_000) if peak_stall_min_v > 0 else 0
    peak_stall_cap_v = max(0.0, float(peak_stall_cap or 0.0))
    if peak_stall_ms > 0 and peak_stall_cap_v <= 0:
        peak_stall_cap_v = 0.01
    n_peak_stall = 0
    mae_dom_ratio_v = max(0.0, float(mae_dom_ratio or 0.0))
    mae_dom_min_hold_ms = int(max(0.0, float(mae_dom_min_hold_min or 0.0)) * 60_000)
    n_mae_dom = 0
    adverse_vel_min_v = max(0.0, float(adverse_vel_min or 0.0))
    adverse_vel_bars = int(round(adverse_vel_min_v)) if adverse_vel_min_v > 0 else 0
    adverse_vel_thr_v = max(0.0, float(adverse_vel_thr or 0.0))
    if adverse_vel_bars > 0 and adverse_vel_thr_v <= 0:
        adverse_vel_thr_v = 0.03
    n_adverse_vel = 0
    grind_exit_bars_v = max(0, int(grind_exit_bars or 0))
    grind_exit_long_only_v = bool(grind_exit_long_only)
    n_grind_exit = 0
    soft_grind_bars_v = max(0, int(soft_grind_bars or 0))
    soft_grind_min_down_v = max(0, int(soft_grind_min_down or 0))
    soft_grind_net_v = max(0.0, float(soft_grind_net or 0.0))
    soft_grind_long_only_v = bool(soft_grind_long_only)
    if soft_grind_bars_v > 0 and soft_grind_net_v <= 0:
        soft_grind_net_v = 0.02
    if soft_grind_bars_v > 0 and soft_grind_min_down_v <= 0:
        soft_grind_min_down_v = max(1, (soft_grind_bars_v * 5) // 8)
    n_soft_grind = 0
    shallow_stuck_min_v = max(0.0, float(shallow_stuck_min or 0.0))
    shallow_stuck_bars = (
        int(round(shallow_stuck_min_v)) if shallow_stuck_min_v > 0 else 0
    )
    shallow_stuck_peak_cap_v = max(0.0, float(shallow_stuck_peak_cap or 0.0))
    shallow_stuck_rc_v = max(0.0, float(shallow_stuck_rc or 0.0))
    if shallow_stuck_bars > 0 and shallow_stuck_peak_cap_v <= 0:
        shallow_stuck_peak_cap_v = 0.01
    if shallow_stuck_bars > 0 and shallow_stuck_rc_v <= 0:
        shallow_stuck_rc_v = 0.01
    shallow_stuck_long_only_v = bool(shallow_stuck_long_only)
    n_shallow_stuck = 0
    ct_shape_min_v = max(0.0, float(ct_shape_min or 0.0))
    ct_shape_bars = int(round(ct_shape_min_v)) if ct_shape_min_v > 0 else 0
    ct_shape_peak_cap_v = max(0.0, float(ct_shape_peak_cap or 0.0))
    ct_shape_stuck_rc_v = max(0.0, float(ct_shape_stuck_rc or 0.0))
    ct_shape_close_rc_v = max(0.0, float(ct_shape_close_rc or 0.0))
    ct_shape_min_mae_v = max(0.0, float(ct_shape_min_mae or 0.0))
    ct_shape_win_down_v = max(0, int(ct_shape_win_down or 0))
    ct_shape_win_net_v = max(0.0, float(ct_shape_win_net or 0.0))
    if ct_shape_bars > 0 and ct_shape_peak_cap_v <= 0:
        ct_shape_peak_cap_v = 0.01
    if ct_shape_bars > 0 and ct_shape_stuck_rc_v <= 0:
        ct_shape_stuck_rc_v = 0.01
    if ct_shape_bars > 0 and ct_shape_close_rc_v <= 0:
        ct_shape_close_rc_v = 0.03
    if ct_shape_bars > 0 and ct_shape_min_mae_v <= 0:
        ct_shape_min_mae_v = 0.03
    if ct_shape_bars > 0 and ct_shape_win_down_v <= 0:
        ct_shape_win_down_v = max(1, ct_shape_bars // 2)
    if ct_shape_bars > 0 and ct_shape_win_net_v <= 0:
        ct_shape_win_net_v = 0.01
    ct_shape_net_last_v = max(0.0, float(ct_shape_net_last or 0.0))
    ct_shape_max_mae_gap_v = max(0.0, float(ct_shape_max_mae_gap or 0.0))
    ct_shape_min_depth_v = max(0.0, float(ct_shape_min_depth or 0.0))
    ct_shape_max_bounce_v = max(0.0, float(ct_shape_max_bounce or 0.0))
    ct_shape_max_hold_ms = (
        int(float(ct_shape_max_hold_min) * 60_000)
        if float(ct_shape_max_hold_min or 0) > 0
        else 0
    )
    ct_shape_min_hold_ms = (
        int(float(ct_shape_min_hold_min) * 60_000)
        if float(ct_shape_min_hold_min or 0) > 0
        else 0
    )
    ct_shape_min_peak_v = max(0.0, float(ct_shape_min_peak or 0.0))
    ct_shape_no_touch_v = bool(ct_shape_no_touch)
    ct_shape_long_only_v = bool(ct_shape_long_only)
    n_ct_shape = 0
    vh_exit_on = bool(vh_exit)
    n_vh_exit = 0
    park2_exit_on = bool(park2_exit)
    park2_drop3_on = bool(park2_drop3)
    n_park2_exit = 0
    park4_exit_on = bool(park4_exit)
    n_park4_exit = 0
    fade3_exit_on = bool(fade3_exit)
    n_fade3_exit = 0
    act10_exit_on = bool(act10_exit)
    n_act10_exit = 0
    wif_exit_on = bool(wif_exit)
    n_wif_exit = 0
    aave_exit_on = bool(aave_exit)
    n_aave_exit = 0
    pnut_exit_on = bool(pnut_exit)
    n_pnut_exit = 0
    fart_exit_on = bool(fart_exit)
    n_fart_exit = 0
    bera_exit_on = bool(bera_exit)
    n_bera_exit = 0
    cap_exit_on = bool(cap_exit)
    n_cap_exit = 0
    dood_exit_on = bool(dood_exit)
    n_dood_exit = 0
    plat_exit_on = bool(plat_exit)
    n_plat_exit = 0
    aixbt_exit_on = bool(aixbt_exit)
    n_aixbt_exit = 0
    shallow_mae_thr_v = max(0.0, float(shallow_mae_thr or 0.0))
    shallow_mae_peak_cap_v = max(0.0, float(shallow_mae_peak_cap or 0.0))
    if shallow_mae_thr_v > 0 and shallow_mae_peak_cap_v <= 0:
        shallow_mae_peak_cap_v = 0.01
    shallow_mae_long_only_v = bool(shallow_mae_long_only)
    n_shallow_mae = 0
    soft_peak_mae_thr_v = max(0.0, float(soft_peak_mae_thr or 0.0))
    soft_peak_mae_lo_v = max(0.0, float(soft_peak_mae_lo or 0.0))
    soft_peak_mae_hi_v = max(0.0, float(soft_peak_mae_hi or 0.0))
    if soft_peak_mae_thr_v > 0:
        if soft_peak_mae_lo_v <= 0:
            soft_peak_mae_lo_v = 0.01
        if soft_peak_mae_hi_v <= soft_peak_mae_lo_v:
            soft_peak_mae_hi_v = soft_peak_mae_lo_v + 0.01
    soft_peak_mae_long_only_v = bool(soft_peak_mae_long_only)
    n_soft_peak_mae = 0
    ake_pre30_v = max(0.0, float(ake_pre30 or 0.0))
    ake_fast_hold_ms = (
        int(float(ake_fast_min) * 60_000) if float(ake_fast_min or 0) > 0 else 15 * 60_000
    )
    ake_fast_close_v = max(0.0, float(ake_fast_close or 0.0))
    ake_fast_on = ake_pre30_v > 0 and ake_fast_hold_ms > 0 and ake_fast_close_v > 0
    n_ake_fast = 0
    n_trail_half = 0
    n_trail_rejoin = 0
    trail_on = trail_arm_v > 0
    trail_confirm_ms = (
        int(float(trail_confirm_sec) * 1000) if float(trail_confirm_sec or 0) > 0 else 0
    )
    trail_confirm_1m_n = max(0, int(trail_confirm_1m or 0))
    trail_1m_close_on = bool(trail_1m_close)
    # 1m-bar confirm wins over time confirm when both set.
    if trail_confirm_1m_n > 0:
        trail_confirm_ms = 0
    day_pnl_regime_on = bool(day_pnl_regime)
    day_green_trail_arm_v = max(0.0, float(day_green_trail_arm or 0.0))
    day_green_trail_gap_v = max(0.0, float(day_green_trail_gap or 0.0))
    day_regime_red_thr_v = max(0.0, float(day_regime_red_thr or 0.0))
    day_regime_recover_thr_v = max(0.0, float(day_regime_recover_thr or 0.0))
    day_loose_thr_mult_v = float(day_loose_thr_mult or 1.0)
    if day_loose_thr_mult_v < 1.0:
        day_loose_thr_mult_v = 1.0
    trail_wide_if_acct_green_v = bool(trail_wide_if_acct_green)
    sl_sibling_flat_v = bool(sl_sibling_flat)
    wave_probe_v = bool(wave_probe)
    skip_board_head_n = max(0, int(skip_board_head or 0))
    max_board_pick_rank_n = max(0, int(max_board_pick_rank or 0))
    skip_short_prior1h_against_on = bool(skip_short_prior1h_against)
    long_require_rank_h_v = max(0, int(long_require_rank_h or 0))
    long_require_top_n_v = max(1, int(long_require_top_n or 5))
    max_new_per_poll_n = max(0, int(max_new_per_poll or 0))
    max_new_at_open_n = max(0, int(max_new_at_open or 0))
    skip_head_at_open_v = bool(skip_head_at_open)
    skip_board_nth_n = max(0, int(skip_board_nth or 0))
    defer_board_head_v = bool(defer_board_head)
    skip_entry_at_open_v = bool(skip_entry_at_open)
    open_refill_delay_v = max(0, int(open_refill_delay_sec or 0))
    bj01_rev_on = bool(bj01_rev_entry)
    if bj01_entry_hours is None:
        bj01_hours = (0, 1) if bj01_rev_on else ()
    else:
        bj01_hours = tuple(
            int(h) % 24 for h in (bj01_entry_hours or ()) if h is not None
        )
    bj01_wave_n_v = max(1, int(bj01_wave_n or 3))
    bj01_new_per_wave_v = max(0, int(bj01_new_per_wave or 0))
    fixed_slot_frac_v = max(0.0, float(fixed_slot_frac or 0.0))
    risk_sleeve_frac_v = max(0.0, min(1.0, float(risk_sleeve_frac or 0.0)))
    risk_sleeve_seed_v = float(risk_sleeve_seed or 0.0)
    if risk_sleeve_seed_v <= 0:
        risk_sleeve_seed_v = float(eq0)
    vault = 0.0
    n_risk_sleeve_bank = 0
    n_risk_sleeve_refill = 0

    def _bj01_n_cap(n_held: int) -> int:
        room = max(0, int(max_slots) - int(n_held))
        if bj01_new_per_wave_v > 0:
            return min(bj01_new_per_wave_v, room)
        return max(0, min(bj01_wave_n_v - int(n_held), room))
    bj01_size_half0_v = bool(bj01_size_half0)
    bj01_live_size_v = bool(bj01_live_size)
    bj01_wave_frac_v = float(bj01_wave_frac if bj01_wave_frac is not None else 0.5)
    if bj01_wave_frac_v <= 0:
        bj01_wave_frac_v = 0.5
    if bj01_wave_frac_v > 1.0:
        bj01_wave_frac_v = 1.0
    bj01_min_abs_v = max(0.0, float(bj01_min_abs_ret or 0.0))
    bj01_t24_min_abs_v = max(0.0, float(bj01_ticker_24h_min_abs or 0.0))
    n_skip_bj01_t24 = 0
    bj01_turn_thr_v = max(0.0, float(bj01_turn_thr or 0.0))
    bj01_dom_amp_v = max(1.0, float(bj01_dom_amp_ratio or 1.0))
    bj01_scan_n_v = max(bj01_wave_n_v, int(bj01_scan_n or 80))
    bj01_pad_other_v = bool(bj01_pad_other)
    bj01_invert_entry_v = bool(bj01_invert_entry)
    bj01_pool_skip_blocked_v = bool(bj01_pool_skip_blocked)
    bj01_skip_head_long_only_v = bool(bj01_skip_head_long_only)
    bj01_skip_h1_h0_long_div_v = bool(bj01_skip_h1_after_h0_long_div)
    bj01_clock_shift_h_v = int(bj01_clock_shift_h or 0) % 24
    # 顺延后的「0 点 / 1 点」。shift=0 时就是 0 和 1。
    bj01_rule_h0 = bj01_clock_shift_h_v
    bj01_rule_h1 = (bj01_clock_shift_h_v + 1) % 24
    if bj01_carry_shift_h is None:
        bj01_carry_shift_h_v = bj01_clock_shift_h_v
    else:
        bj01_carry_shift_h_v = int(bj01_carry_shift_h) % 24
    bj_day_shift_h_v = int(bj_day_shift_h or 0) % 24

    def _bj_day_str(ts_ms: int) -> str:
        """Session day. With bj_day_shift_h=12, BJ 12:00 starts a new day."""
        if bj_day_shift_h_v <= 0:
            return datetime.fromtimestamp(int(ts_ms) / 1000.0, bt.BJ).strftime(
                "%Y-%m-%d"
            )
        adj = int(ts_ms) - bj_day_shift_h_v * int(bt.HOUR_MS)
        return datetime.fromtimestamp(adj / 1000.0, bt.BJ).strftime("%Y-%m-%d")
    bj01_enter_head_skip_v = bool(bj01_enter_head_skip)
    bj01_entry_skip_abs_v = max(0.0, float(bj01_entry_skip_abs_ret or 0.0))
    bj01_short_min_abs_v = max(0.0, float(bj01_short_min_abs_ret or 0.0))
    bj01_long_max_abs_v = max(0.0, float(bj01_long_max_abs_ret or 0.0))
    _mix_pol = str(bj01_mix_policy or "").strip().lower()
    bj01_mix_policy_v = _mix_pol if _mix_pol in {"no_long", "skip"} else ""
    _thin_mode_raw = str(bj01_thin_mode or "").strip().lower()
    bj01_thin_mode_v = (
        _thin_mode_raw
        if _thin_mode_raw in {"skip_mild_thin", "size_thin"}
        else ""
    )
    bj01_thin_vol_pct_v = min(0.95, max(0.05, float(bj01_thin_vol_pct or 0.5)))
    bj01_mild_ar_v = max(0.0, float(bj01_mild_ar or 0.0))
    bj01_thin_size_mult_v = float(bj01_thin_size_mult or 0.5)
    if bj01_thin_size_mult_v <= 0:
        bj01_thin_size_mult_v = 0.5
    if bj01_thin_size_mult_v > 1.0:
        bj01_thin_size_mult_v = 1.0
    bj01_thin_insts: set[str] = set()
    n_skip_bj01_thin = 0
    n_bj01_thin_sized = 0
    n_bug_bj01_thin = 0
    bj01_log_picks_v = bool(bj01_log_picks)
    bj01_pick_log: list[dict] = []
    bj01_day_side_sticky_v = bool(bj01_day_side_sticky)
    bj01_thin_skip_when_unreliable_v = bool(bj01_thin_skip_when_unreliable)
    bj01_next_hour_cool_after_long_wash_v = bool(bj01_next_hour_cool_after_long_wash)
    bj01_sticky_side: str | None = None
    bj01_sticky_day: str | None = None
    n_bj01_sticky_use = 0
    n_bj01_sticky_set = 0
    n_bj01_sticky_clear = 0
    n_bj01_thin_skip_unrel = 0
    n_skip_bj01_next_hour_cool = 0
    # Keys "YYYY-MM-DD:H" — long new entries blocked that BJ hour.
    bj01_long_cool_hours: set[str] = set()
    _thin_strict = str(os.environ.get("BT_THIN_STRICT") or "").strip() in (
        "1",
        "true",
        "True",
        "yes",
    )
    bj01_waves_done: set[str] = set()
    bj01_wave_at_ms_v: dict[str, int] = {}
    for _wk, _wt in dict(bj01_wave_at_ms or {}).items():
        try:
            _wti = int(_wt)
        except (TypeError, ValueError):
            continue
        if _wti > 0:
            bj01_wave_at_ms_v[str(_wk)] = _wti
    bj01_wave_delay_ms_v = int(max(0.0, float(bj01_wave_delay_sec or 0.0)) * 1000.0)
    bj01_rerank_last_v = bool(bj01_rerank_last)
    bj01_budget_override: float | None = None
    # BJ days where an H0 long was div_exit'd before that day's 01:00.
    bj01_h0_long_div_days: set[str] = set()
    n_enter_bj01 = 0
    n_skip_bj01_hour = 0
    n_skip_bj01_empty = 0
    n_skip_bj01_h1_h0div = 0
    wave_sl_hour: dict[str, int] = {}
    day_regime_anchor_v = str(day_regime_anchor or "acct").strip().lower()
    if day_regime_anchor_v not in {"acct", "majors_align"}:
        day_regime_anchor_v = "acct"
    day_regime_tight_block_v = bool(day_regime_tight_block_entry)
    div_keep_when_loose_v = bool(div_keep_when_loose)
    _seed_tight_set = seed_day_regime_tight is not None
    _seed_tight_v = bool(seed_day_regime_tight) if _seed_tight_set else False
    day_regime_tight = bool(_seed_tight_v)  # sticky; BJ day reset below
    day_trail_wide = False  # 追踪豪放，与开仓紧收分开
    _seed_hedge_side = str(seed_hedge_flow_side or "").strip().lower()
    if _seed_hedge_side not in {"long", "short"}:
        _seed_hedge_side = ""
    n_day_green_loose = 0
    n_day_red_tight = 0
    n_skip_regime_tight = 0
    trail_cool_ms = (
        int(float(trail_cool_h) * bt.HOUR_MS) if float(trail_cool_h or 0) > 0 else 0
    )
    n_trail = 0
    n_trail_confirm_arm = 0
    n_trail_confirm_flat = 0
    n_trail_confirm_cancel = 0
    n_skip_trail_cool = 0
    trail_block_until: dict[str, int] = {
        str(k): int(v)
        for k, v in dict(seed_trail_cool_until or {}).items()
        if str(k).strip() and int(v or 0) > 0
    }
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
    n_major_flat = 0
    n_major_flat_legs = 0
    n_major_flat_soft = 0
    n_major_flat_soft_legs = 0
    major_reclaim_on = bool(major_reclaim_day_open)
    major_gate_on = float(skip_major_up or 0) > 0 or major_reclaim_on
    flat_short_major_on = bool(flat_short_on_major_up) and major_gate_on
    major_flat_min_btc_v = max(0.0, float(major_flat_min_btc or 0.0))
    major_flat_poll_on = bool(major_flat_poll)
    major_flat_only_flow_long_on = bool(major_flat_only_if_flow_long)
    major_flat_soft_thr_frac_v = max(0.0, float(major_flat_soft_thr_frac or 0.0))
    major_flat_soft_keep_profit_on = bool(major_flat_soft_keep_profit)
    freeze_long_sl_day_cap_v = max(0, int(freeze_long_sl_day_cap or 0))
    dom_amp_ratio_v = max(1.0, float(dom_amp_ratio or 1.0))
    dom_count_margin_v = max(0, int(dom_count_margin or 0))
    dom_bidirectional_v = bool(dom_bidirectional)
    ugl_dom_one_wave_v = bool(ugl_dom_one_wave)
    ugl_dom_stop_red_v = bool(ugl_dom_stop_red)
    ugl_dom_stop_red_frac_v = max(0.0, float(ugl_dom_stop_red_frac or 0.0))
    ugl_dom_recheck_v = bool(ugl_dom_recheck)
    ugl_dom_hour_fill_v = bool(ugl_dom_hour_fill)
    ugl_dom_fill_gap_min_v = max(0.0, float(ugl_dom_fill_gap_min or 0.0))
    dom_wave_day: str | None = None
    dom_filled_day: str | None = None
    dom_fill_hour: str | None = None
    dom_fill_ts = 0
    freeze_long_sl_day: str | None = None
    freeze_long_sl_count = 0
    n_freeze_long_sl_cool = 0
    major_flat_short_cool_h_v = max(0.0, float(major_flat_short_cool_h or 0.0))
    short_sl_dump_cool_h_v = max(0.0, float(short_sl_dump_cool_h or 0.0))
    short_sl_board_cool_bj_day_on = bool(short_sl_board_cool_bj_day)
    bj_flat_loss_short_cool_h_v = max(0.0, float(bj_flat_loss_short_cool_h or 0.0))
    major_flat_short_cool_until = 0
    n_skip_major_flat_btc = 0
    n_skip_major_flat_cool = 0
    n_short_sl_dump_cool = 0
    n_bj_flat_loss_short_cool = 0
    major_sticky_on = bool(major_up_sticky_day) and major_gate_on
    from okxuai.f_major_up import resolve_major_up_policy as _resolve_mup

    major_up_pol = _resolve_mup(
        major_up_policy=str(major_up_policy or ""),
        major_up_short_gainers=bool(major_up_short_gainers),
        major_up_long_gainers=bool(major_up_long_gainers),
        major_up_long_losers=bool(major_up_long_losers),
        major_up_thr_no_entry=bool(major_up_thr_no_entry),
    )
    # One exclusive track — do not re-derive from stacked bools below.
    major_up_thr_no_entry_on = bool(major_up_pol.thr_no_entry)
    thr_no_entry_short_reopen_v = bool(thr_no_entry_short_reopen)
    major_up_freeze_board_on = bool(major_up_pol.freeze)
    if major_up_pol.flat_short_on_major_up is not None:
        flat_short_major_on = (
            bool(major_up_pol.flat_short_on_major_up) and major_gate_on
        )
    major_flip_long_on = bool(major_up_flip_long) and major_gate_on
    if major_up_pol.force_flip_long_off:
        major_flip_long_on = False
    major_flip_long_min_btc_v = max(0.0, float(major_flip_long_min_btc or 0.0))
    n_skip_flip_long_btc = 0
    n_skip_flip_long_nochase = 0
    n_enter_ugs = 0
    n_enter_ugl = 0
    n_enter_ull = 0
    n_enter_uls = 0
    n_skip_thr_no_entry = 0
    day_up_freeze_day: str | None = None
    day_up_freeze_board: dict | None = None  # {rets, vols} frozen at first thr hit
    day_up_dom_ok: bool | str | None = None  # ugl_dom: True/"long"/"short"/False=block hour
    dom_block_hour: str | None = None  # fill hour of last non-dominate (recheck next hour)
    thr_no_entry_day: str | None = None  # BJ day sticky: 达标涨后禁开 (baseline only)
    major_reclaim_lost_flat_on = bool(major_reclaim_lost_flat_long) and major_reclaim_on
    major_reclaim_lost_mode_v = str(major_reclaim_lost_mode or "gate").strip().lower()
    if major_reclaim_lost_mode_v not in {"gate", "btc", "either_leg"}:
        major_reclaim_lost_mode_v = "gate"
    major_peak_fade_on = bool(major_peak_fade_flat_long)
    major_peak_fade_arm_v = max(0.0, float(major_peak_fade_arm or 0.0))
    major_peak_fade_gap_v = max(0.0, float(major_peak_fade_gap or 0.0))
    major_peak_fade_mode_v = str(major_peak_fade_mode or "btc").strip().lower()
    if major_peak_fade_mode_v not in {"btc", "either", "both"}:
        major_peak_fade_mode_v = "btc"
    major_peak_fade_force_short_v = bool(major_peak_fade_force_short) and major_peak_fade_on
    major_reclaim_hold_h_v = max(0.0, float(major_reclaim_hold_h or 0.0))
    major_block_day: str | None = None  # BJ day when sticky major block armed
    major_reclaim_hit_day: str | None = None  # BJ day when majors_up seen (for lost-flat)
    major_fade_short_day: str | None = None
    major_day_peak_ret = 0.0
    major_day_peak_day: str | None = None
    major_reclaim_above_streak = 0
    major_reclaim_streak_day: str | None = None
    major_reclaim_streak_hour: int | None = None
    n_skip_major_sticky = 0
    n_enter_major_long = 0
    n_major_reclaim_lost_flat = 0
    n_major_reclaim_lost_flat_legs = 0
    n_major_peak_fade_flat = 0
    n_major_peak_fade_flat_legs = 0
    n_skip_major_fade_short = 0
    n_skip_reclaim_hold = 0
    bounce_guard_on = bool(flat_short_bounce_guard)
    bounce_need_hl = bool(bounce_guard_need_hl)
    bounce_btc_min = float(bounce_guard_btc_min or 0.0)
    bounce_loss_frac = min(1.0, max(0.0, float(bounce_guard_loss_frac or 0.0)))
    bounce_or_o24 = bool(bounce_guard_or_open24_improve)
    bounce_min_avg_loss = max(0.0, float(bounce_guard_min_avg_loss or 0.0))
    bounce_sticky_on = bool(bounce_guard_sticky) and bounce_guard_on
    bounce_block_day: str | None = None
    n_bounce_flat = 0
    n_bounce_flat_legs = 0
    n_skip_bounce_guard = 0
    skip_btc_day_v = max(0.0, float(skip_short_btc_day_ret or 0.0))
    n_skip_btc_day = 0
    skip_btc_h1_thr_v = max(0.0, float(skip_short_after_btc_h1_thr or 0.0))
    btc_h1_block_day: str | None = None
    n_skip_btc_h1 = 0
    block_short_before_h = max(0, min(23, int(block_short_before_bj_hour or 0)))
    n_skip_bj_morning = 0
    flat_shorts_bj_on = bool(flat_shorts_bj_open)
    flat_all_bj_on = bool(flat_all_bj_open)
    flat_bj_carry_on = bool(flat_bj_carry_1h) and not flat_all_bj_on
    flat_bj_carry_short_only_v = bool(flat_bj_carry_short_only)
    flat_loss_bj_on = (
        bool(flat_loss_bj_open) and not flat_all_bj_on and not flat_bj_carry_on
    )
    n_bj_open_flat = 0
    n_bj_open_flat_legs = 0
    n_bj_open_flat_loss = 0
    n_bj_open_flat_loss_legs = 0
    n_bj_carry_1h_flat = 0
    n_bj_carry_1h_flat_legs = 0
    bj_carry_insts: set[str] = set()
    bj_carry_hour_ts = 0
    major_ref = str(major_up_ref or "board_rank").strip().lower()
    if major_ref == "open24":  # legacy name for board open-Nh rank
        major_ref = "board_rank"
    if major_reclaim_on:
        major_ref = "day_open"
    if major_ref not in {"board_rank", "day_open", "open4h"}:
        major_ref = "board_rank"
    # (bj_day, inst) -> first open of that BJ day (1H maps or majors_maps)
    bj_day_open_px: dict[tuple[str, str], float] = {}
    majors_maps_v = majors_maps if isinstance(majors_maps, dict) else None
    majors_bar_ms_v = max(1_000, int(majors_maps_bar_ms or 60_000))
    # Fine track: majors_maps set. Living 基线1m uses bar≥60s; kicked 1s uses 1s.
    fine_use_1m = bool(majors_maps_v is not None and majors_bar_ms_v >= 60_000)
    fine_use_1s = bool(majors_maps_v is not None and not fine_use_1m)
    n_skip_bounce = 0
    n_skip_up24 = 0
    n_skip_down24 = 0
    n_skip_short_worsen = 0
    max_bounce = float(max_bounce_from_low24 or 0.0)
    up24_thr = float(skip_if_up_move_24h or 0.0)
    down24_thr = float(skip_if_down_move_24h or 0.0)
    pnl_long_sum = 0.0
    pnl_short_sum = 0.0
    n_exit_long = 0
    n_exit_short = 0
    n_tp_long = 0
    n_sl_long = 0
    n_tp_short = 0
    n_sl_short = 0
    n_skip_day_melt = 0
    n_day_melt = 0
    n_day_melt_unfreeze = 0
    day_start_mtm = float(eq0)
    day_peak_mtm = float(eq0)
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
    peak_dd_trip_eq = 0.0
    n_peak_dd = 0
    n_skip_peak_dd = 0
    n_peak_dd_flat_legs = 0
    n_peak_dd_ratchet = 0
    profit_lock_f = max(0.0, float(profit_lock_frac or 0.0))
    profit_lock_armed = False
    profit_lock_eq = 0.0
    profit_lock_saw_dip = False
    n_profit_lock = 0
    n_skip_profit_lock = 0
    n_profit_lock_unlock = 0
    melt_frac = max(0.0, float(daily_loss_frac or 0.0))
    melt_cross_day = bool(daily_loss_cross_day)
    melt_on_trigger = str(daily_loss_on_trigger or "block").strip().lower()
    if melt_on_trigger not in {"block", "half_flat", "full_flat"}:
        melt_on_trigger = "block"
    day_sl_cap = max(0, int(daily_sl_cap or 0))
    day_sl_flat_on = bool(daily_sl_flat) and day_sl_cap > 0
    n_skip_day_sl_cap = 0
    n_day_sl_cap = 0
    n_day_sl_flat = 0
    n_day_sl_flat_legs = 0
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
    day_flow = str(day_flow_mode or "off").strip().lower()
    if day_flow in {"0", "false", "none", ""}:
        day_flow = "off"
    if day_flow not in {
        "off",
        "block_short_up",
        "flip_long_up",
        "block_both_up",
        "short_if_down",
        "short_if_both_down",
        "short_if_hour_or_down",
        "hour_red_short_or_green_long_losers",
        "ma5_slope_side",
        "long_losers_up",
        "long_losers_both_up",
        "both_sides",
        "both_sides_hour",
        "hour_board_count",
        "hour_board_count_keep",
        "hour_btc_ret",
        "flip_sticky_band",
        "flip_day_and_hour",
        "flip_both_majors",
        "day_or_board",
        # Same-BJ-day BTC vs day-open: open with the move; do NOT flat opposite legs
        # (new side fills free slots → crude account hedge).
        "hedge_day_open",
        "hedge_day_open_prior",
        "hedge_split_day_open",
        "hedge_split_day_open_flat",
        "hedge_band_day_open",
        "hedge_band_day_open_hs",
        "hedge_band_day_open_hy",
        "hedge_band_day_open_fl",
        "hedge_band_day_open_flhs",
        "hedge_band_day_open_wt",
        "hedge_band_day_open_wths",
        "hedge_band_day_open_flwt",
        "hedge_band_day_open_flwths",
    }:
        day_flow = "off"
    day_flow_on = day_flow != "off"
    day_flow_thr = max(0.0, float(day_flow_btc_thr or 0.0))
    # Asymmetric hedge_day_open: long uses day_flow_thr; short uses thr_short if >0.
    _thr_short_in = float(day_flow_btc_thr_short or 0.0)
    day_flow_thr_short = (
        max(0.0, _thr_short_in) if _thr_short_in > 0 else float(day_flow_thr)
    )
    skip_short_while_majors_green_on = bool(skip_short_while_majors_green)
    _hard_in = float(day_flow_btc_hard_thr or 0.0)
    _band_modes = {
        "hedge_band_day_open",
        "hedge_band_day_open_hs",
        "hedge_band_day_open_hy",
        "hedge_band_day_open_fl",
        "hedge_band_day_open_flhs",
        "hedge_band_day_open_wt",
        "hedge_band_day_open_wths",
        "hedge_band_day_open_flwt",
        "hedge_band_day_open_flwths",
    }
    if day_flow in _band_modes:
        day_flow_hard_thr = (
            _hard_in if _hard_in > 0 else (day_flow_thr * 2.0 if day_flow_thr > 0 else 0.01)
        )
        if day_flow_hard_thr < day_flow_thr:
            day_flow_hard_thr = day_flow_thr
    else:
        day_flow_hard_thr = max(0.0, _hard_in)
    _fl_in = float(day_flow_from_low_thr or 0.0)
    if day_flow in {
        "hedge_band_day_open_fl",
        "hedge_band_day_open_flhs",
        "hedge_band_day_open_flwt",
        "hedge_band_day_open_flwths",
    }:
        day_flow_from_low = _fl_in if _fl_in > 0 else 0.01
    else:
        day_flow_from_low = 0.0
    band_wait_mode = day_flow in {
        "hedge_band_day_open_wt",
        "hedge_band_day_open_wths",
        "hedge_band_day_open_flwt",
        "hedge_band_day_open_flwths",
    }
    hedge_flip_free_n = max(0, int(hedge_flip_free_slots or 0))
    hedge_flip_flat_all_losers_on = bool(hedge_flip_flat_all_losers)
    n_hedge_flip_flat = 0
    n_hedge_flip_flat_legs = 0
    last_hedge_flow_side: str | None = _seed_hedge_side or None
    # hedge_split_*: None = still dual half/half; "long"|"short" = locked side.
    hedge_split_locked_side: str | None = None
    hedge_split_pending_flat = False
    n_hedge_split_lock = 0
    n_hedge_split_flat_legs = 0
    # hedge_band: S0 short|wait / SS confirmed short / S1 soft long / S2 hard long
    hedge_band_state: str = "S0"
    hedge_band_day_low: float | None = None
    n_hedge_band_s1 = 0
    n_hedge_band_s2 = 0
    n_hedge_band_ss = 0
    n_hedge_band_revert = 0
    n_hedge_band_flat_short = 0
    n_hedge_band_flat_long = 0
    n_hedge_band_s1_from_low = 0
    div_exit_thr_v = max(0.0, float(div_exit_thr or 0.0))
    div_exit_min_btc_v = max(0.0, float(div_exit_min_btc or 0.0))
    div_exit_min_hold_ms = (
        int(float(div_exit_min_hold_sec or 0.0) * 1000.0)
        if float(div_exit_min_hold_sec or 0.0) > 0
        else 0
    )
    div_cool_ms = (
        int(float(div_cool_h) * bt.HOUR_MS) if float(div_cool_h or 0.0) > 0 else 0
    )
    n_div_exit = 0
    n_div_exit_legs = 0
    div_exit_keep_profit_on = bool(div_exit_keep_profit)
    div_exit_against_v = bool(div_exit_against)
    div_exit_adverse_thr_v = max(0.0, float(div_exit_adverse_thr or 0.0))
    div_entry_thr_v = max(0.0, float(div_entry_thr or 0.0))
    div_entry_max_lead_v = max(0.0, float(div_entry_max_lead or 0.0))
    div_lookback_h_v = max(0.0, float(div_lookback_h or 0.0))
    n_skip_div_entry = 0
    n_skip_div_chase = 0
    n_skip_div_exit_profit = 0
    # majors thr fixed both (≥2/3); arg ignored (avg/btc removed)
    _ = majors_ref  # call-site compat
    band_ss_short_on = bool(band_ss_allow_short)
    band_long_hard_only_on = bool(band_long_hard_only)
    post_red_cool_v = max(0.0, float(post_red_cool_ret or 0.0))
    post_red_block_today = False
    next_day_post_red_block = False
    n_skip_post_red = 0
    # 涨幅日开多必须走跌幅冻榜（与 long_from_losers 等价，模式自带）
    if day_flow in {
        "long_losers_up",
        "long_losers_both_up",
        "hour_red_short_or_green_long_losers",
        "ma5_slope_side",
    }:
        long_from_losers_on = True
    allow_mid = bool(allow_mid_refill)
    if bj01_wave_at_ms_v or bj01_wave_delay_ms_v > 0:
        # 对账：延迟波必须走 mid poll；_run_bj01_rev 仍独占，不会改成小时内乱补。
        allow_mid = True
    elif bj01_rev_on:
        # 仅 0/1 点整点开仓，禁止小时内补仓。
        allow_mid = False
    legacy_px_on = bool(legacy_ac24_px)
    force_entry_short_on = bool(force_entry_short)
    n_skip_day_flow = 0
    n_enter_day_flow_long = 0
    n_ma5_flip_flat = 0
    n_ma5_flip_flat_legs = 0
    # Sticky 4H-MA5 side: up→long, down→short; flat keeps last side (默认空).
    ma5_regime: str = "short"
    # Sticky hour-board / hour-btc side for hour_* day_flow modes (默认空).
    hour_side_regime: str = _seed_hedge_side if _seed_hedge_side else "short"
    short_worsen_on = bool(short_still_worsening)
    prior_2h_trend_on = bool(entry_prior_2h_trend)
    n_skip_prior_2h = 0
    n_skip_prior1h_against = 0
    n_skip_long_short_h = 0
    n_skip_max_board_rank = 0
    btc_lag_skip_thr = max(0.0, float(entry_btc_lag_skip or 0.0))
    btc_lag_lookback_m = max(1, int(entry_btc_lag_min or 5))
    btc_lag_long_only_v = bool(entry_btc_lag_long_only)
    n_skip_btc_lag = 0
    prior1h_ext_v = max(0.0, float(entry_skip_prior1h_ext or 0.0))
    prior1h_ext_short_only_v = bool(entry_skip_prior1h_ext_short_only)
    n_skip_prior1h_ext = 0
    rank_h = max(1, int(board_rank_h or 24))
    short_skip_prior_rally_v = max(0.0, float(short_skip_prior_rally or 0.0))
    short_skip_div_reentry_on = bool(short_skip_div_reentry)
    n_skip_prior_rally = 0
    n_skip_div_reentry = 0
    div_exit_short_day: dict[str, set[str]] = {}

    def _prior_rally(inst: str, now_ts: int) -> float | None:
        """Peak rally in the 12h before the rank window. Completed 1H only."""
        hour = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        end = hour - rank_h * bt.HOUR_MS
        start = end - 12 * bt.HOUR_MS
        m = maps.get(inst) or {}
        first = None
        peak = None
        t = start
        while t < end:
            row = m.get(int(t))
            t += bt.HOUR_MS
            if not row:
                continue
            try:
                o, h = float(row[1]), float(row[2])
            except Exception:
                continue
            if o <= 0 or h <= 0:
                continue
            if first is None:
                first = o
            peak = h if peak is None else max(peak, h)
        if first is None or peak is None or first <= 0:
            return None
        return peak / first - 1.0
    peak_dd_f = max(0.0, float(peak_dd_frac or 0.0))
    peak_dd_flat_on = bool(peak_dd_flat)
    dual_mode = str(trend_dual or "off").strip().lower()
    if dual_mode not in {"off", "eth", "and", "or", "any", "both"}:
        dual_mode = "off"
    if dual_mode == "both":
        dual_mode = "and"
    if dual_mode == "any":
        dual_mode = "or"
    dual_opp_v = bool(entry_dual_opposite)
    n_enter_dual_opp = 0

    def _leg_key(inst: str, side: str) -> str:
        if not dual_opp_v:
            return str(inst)
        s = "long" if str(side or "").lower() == "long" else "short"
        return f"{inst}::{s}"

    def _held_real_insts() -> set[str]:
        if not dual_opp_v:
            return set(open_legs.keys())
        return {str(getattr(L, "inst", "") or "") for L in open_legs.values()}

    def _real_inst(key: str, leg: Leg6 | None = None) -> str:
        if leg is not None:
            ri = str(getattr(leg, "inst", "") or "")
            if ri:
                return ri
        k = str(key or "")
        if dual_opp_v and "::" in k:
            return k.rsplit("::", 1)[0]
        return k
    displace_on = bool(board_displace_filter)
    skip_dd6 = max(0.0, float(skip_dd_6h or 0.0))
    if skip_dd_6h_long is None:
        skip_dd6_long = skip_dd6
    else:
        skip_dd6_long = max(0.0, float(skip_dd_6h_long))
    n_skip_dd6 = 0
    max_abs_eff = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
    require_top_all = bool(require_top_n_all_abs)
    min_age_days = max(0.0, float(min_list_age_days or 0.0))
    age_map: dict[str, int] = dict(list_times or {})
    if min_age_days > 0 and not age_map:
        try:
            from okxuai.history import load_inst_list_times

            age_map = load_inst_list_times()
        except Exception:
            try:
                from src.okxuai.history import load_inst_list_times

                age_map = load_inst_list_times()
            except Exception:
                age_map = {}
    n_skip_young = 0

    def too_young(inst: str, now_ms: int) -> bool:
        if min_age_days <= 0:
            return False
        try:
            from okxuai.history import inst_too_young
        except Exception:
            from src.okxuai.history import inst_too_young

        return bool(
            inst_too_young(
                str(inst),
                int(now_ms),
                min_list_age_days=min_age_days,
                list_times=age_map,
            )
        )

    range_side_cap = max(0, int(trend_range_side_cap or 0))
    flip_flat_on = bool(trend_flip_flat)
    bull_mode = str(trend_bull_mode or "long").strip().lower()
    if bull_mode not in {"long", "block", "short", "half", "mix"}:
        bull_mode = "long"
    range_mode = str(trend_range_mode or "mix").strip().lower()
    if range_mode not in {"mix", "short", "long", "block"}:
        range_mode = "mix"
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
    if trend_on or day_flow_on:
        if dual_mode == "eth" and trend_on:
            trend_closes = build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
        elif dual_mode in {"and", "or"} and trend_on:
            trend_closes = build_bj_daily_closes(maps.get("BTC-USDT-SWAP") or {})
            trend_closes_eth = build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
        else:
            tinst = str(trend_inst or "BTC-USDT-SWAP").strip() or "BTC-USDT-SWAP"
            trend_closes = build_bj_daily_closes(maps.get(tinst) or {})
            if day_flow_on or dual_mode in {"and", "or"}:
                trend_closes_eth = build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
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
    snap_trail = 0
    day_min_mtm = float(eq0)
    daily_fp = None
    if daily_path:
        pth = Path(daily_path)
        pth.parent.mkdir(parents=True, exist_ok=True)
        daily_fp = pth.open("w", encoding="utf-8-sig", newline="")
        hdr = [zh for _k, zh in DAILY_CSV_COLS]
        if risk_sleeve_frac_v > 0:
            hdr.extend(["保险柜", "交易仓权益"])
        csv.writer(daily_fp).writerow(hdr)
        daily_fp.flush()
    wins = 0
    fund_book = funding if funding is not None else FundingBook()
    inst_stats: dict[str, dict] = {}
    fill_ok_after = int(seed_fills_ok_after_ms or 0)  # after TP/SL wait poll_ms (may cross hour)
    pending_polls: list[int] = []
    cool_ms = int(float(sl_cool_h) * bt.HOUR_MS) if float(sl_cool_h) > 0 else 0
    sl_cool_bj_day_on = bool(sl_cool_bj_day)
    tp_mode = str(tp_reentry or "immediate").strip().lower()
    tp_cool_ms = int(float(tp_cool_h) * bt.HOUR_MS) if float(tp_cool_h) > 0 else 0
    tp_pb = float(tp_pullback_pct or 0.0)
    if tp_pb < 0:
        tp_pb = 0.0
    tp_ladder: list[float] = []
    if tp_pullback_ladder:
        for x in tp_pullback_ladder:
            try:
                v = float(x)
            except (TypeError, ValueError):
                continue
            if v < 0:
                v = 0.0
            tp_ladder.append(v)
    tp_ladder_on = len(tp_ladder) > 0
    tp_pb_on = (
        tp_ladder_on
        or (tp_mode in {"pullback", "pb", "retrace", "retracement"} and tp_pb > 0)
    )
    win_ms = int(entry_window_sec or 0) * 1000
    if win_ms <= 0 or win_ms >= bt.HOUR_MS:
        win_ms = 0  # 0 = no window (full hour)
    block_first_ms = max(0, int(float(entry_block_first_sec or 0) * 1000))
    if block_first_ms >= bt.HOUR_MS:
        block_first_ms = 0
    block_last_ms = max(0, int(float(entry_block_last_sec or 0) * 1000))
    if block_last_ms >= bt.HOUR_MS:
        block_last_ms = 0
    soft_block_last = bool(entry_block_last_require_live) and block_last_ms > 0
    # Live SL/trail = market. Default SLIP; env BT_EXIT_SLIP overrides when arg is None.
    if exit_slip is None:
        _env_slip = os.environ.get("BT_EXIT_SLIP")
        if _env_slip is not None and str(_env_slip).strip() != "":
            slip = float(_env_slip)
        else:
            slip = float(SLIP)
    else:
        slip = float(exit_slip)
    if slip < 0:
        slip = 0.0
    if intrabar is not None:
        try:
            intrabar.liq_lever = float(lever)
            # Price-level market adverse (once). Fee term is taker-only — no 2nd slip.
            intrabar.tp_slip = slip
            intrabar.sl_slip = slip
            # 1m wick at TP/SL price (fill at trigger ± slip); not close-through
            intrabar.tp_through = 0.0
            intrabar.tp_on_close = False
            intrabar.near_tp_frac = float(near_tp_frac or 0)
            intrabar.near_tp_wait_ms = int(float(near_tp_wait_sec or 0) * 1000)
        except Exception:
            pass
    book_sl_m = float(SL_BOOK_MARGIN if sl_book_margin is None else sl_book_margin)
    if book_sl_m < 0:
        book_sl_m = 0.0
    daily_reset_cool_on = bool(daily_reset_cool)

    def _entry_lever(ts: int) -> float:
        if lever_cb is not None:
            try:
                v = float(lever_cb(int(ts)))
                if v > 0:
                    return v
            except Exception:
                pass
        return float(lever)

    def _entry_max_hold(ts: int) -> float:
        if max_hold_cb is not None:
            try:
                v = float(max_hold_cb(int(ts)))
                if v > 0:
                    return v
            except Exception:
                pass
        return float(max_hold_h)

    def _leg_lever(leg: Leg6) -> float:
        v = float(getattr(leg, "lever", 0) or 0)
        return v if v > 0 else float(lever)

    def _leg_max_hold(leg: Leg6) -> float:
        v = float(getattr(leg, "max_hold_h", 0) or 0)
        return v if v > 0 else float(max_hold_h)

    def in_entry_window(now_ts: int, hour_ts: int) -> bool:
        elapsed = int(now_ts) - int(hour_ts)
        if elapsed < 0:
            return False
        if block_first_ms > 0 and elapsed < block_first_ms:
            return False
        # Soft last-N: still in window; candidates filtered later vs ticker-like TopN.
        if (
            block_last_ms > 0
            and (not soft_block_last)
            and elapsed >= bt.HOUR_MS - block_last_ms
        ):
            return False
        if win_ms <= 0:
            return True
        return elapsed < win_ms

    def in_block_last_window(now_ts: int, hour_ts: int) -> bool:
        if block_last_ms <= 0:
            return False
        elapsed = int(now_ts) - int(hour_ts)
        return elapsed >= bt.HOUR_MS - block_last_ms

    def soft_live_top_n(
        now_ts: int, *, long_board: bool = False, entry_side: str = "short"
    ) -> set[str]:
        """Causal proxy for live ticker TopN (deny/新币/max_abs/24h 顺延).

        last ≈ fill_px at now; open24 ≈ 1H open at hour_open-24h.
        Used only when entry_block_last_require_live (compare soft gate).
        """
        now_ts = int(now_ts)
        hour_ts = (now_ts // bt.HOUR_MS) * bt.HOUR_MS
        ref_ts = hour_ts - bt.DAY_MS
        min_vol = float(bt.GATES.get("min_vol") or 10e6)
        max_abs = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
        side = "long" if str(entry_side or "short").lower() == "long" else "short"
        rets: dict[str, float] = {}
        for inst, m1h in maps.items():
            row_ref = m1h.get(ref_ts)
            if not row_ref:
                continue
            try:
                o_ref = float(row_ref[1])
            except Exception:
                continue
            if o_ref <= 0:
                continue
            if inst in vol_idx:
                vol = bt._vol_range(vol_idx[inst], hour_ts - bt.DAY_MS, hour_ts)
                if vol < min_vol:
                    continue
            row_h = m1h.get(hour_ts)
            try:
                o_h = float(row_h[1]) if row_h else o_ref
            except Exception:
                o_h = o_ref
            last = fill_px(inst, o_h, now_ts, fetch=False)
            if last <= 0:
                continue
            rets[inst] = last / o_ref - 1.0
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        top: list[str] = []
        for inst, rr in ordered:
            if inst in deny:
                continue
            if too_young(inst, now_ts):
                continue
            try:
                if abs(float(rr)) >= max_abs:
                    continue
            except Exception:
                continue
            if side == "short" and up24_thr > 0 and saw_up_move_24h(inst, hour_ts, up24_thr):
                continue
            if side == "long" and down24_thr > 0 and saw_down_move_24h(inst, hour_ts, down24_thr):
                continue
            top.append(inst)
            if len(top) >= int(bt.TOP_N):
                break
        return set(top)

    def inst_blocked(inst: str, ts: int) -> str | None:
        if ts < int(sl_cool_until.get(inst) or 0):
            return "sl"
        if ts < int(tp_block_until.get(inst) or 0):
            return "tp"
        if ts < int(trail_block_until.get(inst) or 0):
            return "trail"
        return None

    def rebalance_risk_sleeve() -> None:
        """Move cash between trading ``eq`` and ``vault`` toward sleeve target.

        target = seed + frac×(eq+vault − seed). Locked margin stays in ``eq``.
        """
        nonlocal eq, vault, n_risk_sleeve_bank, n_risk_sleeve_refill
        if risk_sleeve_frac_v <= 0:
            return
        total = float(eq) + float(vault)
        target = float(risk_sleeve_seed_v) + risk_sleeve_frac_v * max(
            0.0, total - float(risk_sleeve_seed_v)
        )
        locked = sum(float(L.margin) for L in open_legs.values())
        target = max(float(target), float(locked))
        if float(eq) > target + 1e-9:
            move = float(eq) - target
            eq = float(eq) - move
            vault = float(vault) + move
            n_risk_sleeve_bank += 1
        elif float(eq) + 1e-9 < target and float(vault) > 0:
            move = min(float(vault), target - float(eq))
            vault = float(vault) - move
            eq = float(eq) + move
            n_risk_sleeve_refill += 1

    def mark_dd(val: float | None = None) -> None:
        """Update peak / max_dd from **realized equity** only.

        Mid-hold MTM marks are intentionally ignored (``val`` unused) so DD is
        fill-path cheap: open/close/topup change ``eq``, not hourly mark-to-market.
        With risk sleeve: peak/DD on total wealth (eq+vault).
        """
        nonlocal peak, min_eq, max_dd, day_min_mtm
        v = float(eq) + (float(vault) if risk_sleeve_frac_v > 0 else 0.0)
        peak = max(peak, v)
        min_eq = min(min_eq, v)
        day_min_mtm = min(day_min_mtm, v)
        if peak > 0:
            max_dd = max(max_dd, (peak - v) / peak * 100.0)

    def flush_day(done_day: str, ts_now: int) -> None:
        nonlocal eq, vault, snap_mtm, snap_enter, snap_tp, snap_sl, snap_maxhold, snap_exit, snap_trail
        nonlocal day_min_mtm, n_topup, topup_sum, blew, day_start_mtm, day_peak_mtm, day_melted, day_sl_count
        nonlocal day_sl_soft_armed, loss_day_streak
        nonlocal next_day_post_red_block
        mtm_trade = float(mtm_eq(ts_now))
        mtm = mtm_trade + (float(vault) if risk_sleeve_frac_v > 0 else 0.0)
        mark_dd()  # realized wealth DD; day report still uses mtm below
        day_pnl = mtm - snap_mtm
        day_ret_frac = (day_pnl / snap_mtm) if snap_mtm else 0.0
        if day_pnl < 0:
            loss_day_streak += 1
        else:
            loss_day_streak = 0
        if post_red_cool_v > 0 and day_ret_frac <= -post_red_cool_v + 1e-15:
            next_day_post_red_block = True
        else:
            next_day_post_red_block = False
        floor = float(topup_floor or 0.0)
        topup = 0.0
        if floor > 0 and mtm < floor:
            topup = floor - mtm
            eq += topup
            rebalance_risk_sleeve()
            mtm_trade = float(mtm_eq(ts_now))
            mtm = mtm_trade + (float(vault) if risk_sleeve_frac_v > 0 else 0.0)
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
            "eq": round(float(eq) + float(vault), 2)
            if risk_sleeve_frac_v > 0
            else round(eq, 2),
            "mtm": round(mtm, 2),
            "day_pnl": round(day_pnl, 2),
            "day_ret_pct": round(day_pnl / snap_mtm * 100.0, 3) if snap_mtm else 0.0,
            "dd": round(max_dd, 2),
            "peak": round(peak, 2),
            "min_mtm": round(day_min_mtm, 2),
            "n_enter": n_enter - snap_enter,
            "n_tp": n_tp - snap_tp,
            "n_trail": n_trail - snap_trail,
            "n_sl": n_sl - snap_sl,
            "n_maxhold": n_maxhold - snap_maxhold,
            "n_exit": n_exit - snap_exit,
            "n_open": len(open_legs),
            "topup": round(topup, 2),
            "topup_cum": round(topup_sum, 2),
            "vault": round(float(vault), 2),
            "eq_trade": round(float(eq), 2),
        }
        daily_log.append(rec)
        extra = ""
        if topup > 0:
            extra = f" topup=+{topup:.1f} cum={topup_sum:.1f}"
        if risk_sleeve_frac_v > 0:
            extra += f" vault={rec['vault']:.1f} trade={rec['eq_trade']:.1f}"
        if daily_fp is not None:
            tag = str(daily_print_tag or "").strip()
            prefix = f"[{tag}] " if tag else ""
            print(
                f"  {prefix}{done_day} mtm={rec['mtm']:.1f} pnl={rec['day_pnl']:+.1f} "
                f"({rec['day_ret_pct']:+.2f}%) dd={rec['dd']:.1f}% "
                f"ent={rec['n_enter']} trail={rec['n_trail']} sl={rec['n_sl']} open={rec['n_open']}"
                f"{extra}",
                flush=True,
            )
            row = [rec[k] for k, _zh in DAILY_CSV_COLS]
            if risk_sleeve_frac_v > 0:
                row.extend([rec["vault"], rec["eq_trade"]])
            csv.writer(daily_fp).writerow(row)
            daily_fp.flush()
        if intrabar is not None and bool(getattr(intrabar, "drop_cache_daily", False)):
            try:
                intrabar.drop_cache()
            except Exception:
                pass
        snap_mtm = mtm
        snap_enter, snap_tp, snap_sl = n_enter, n_tp, n_sl
        snap_trail = n_trail
        snap_maxhold, snap_exit = n_maxhold, n_exit
        day_min_mtm = mtm
        day_start_mtm = mtm
        day_peak_mtm = mtm
        day_melted = False
        day_sl_count = 0
        day_sl_soft_armed = False
        nonlocal fullbook_blocked
        fullbook_blocked = False
        nonlocal fullbook_cond_since
        fullbook_cond_since = None
        nonlocal profit_lock_armed, profit_lock_eq, profit_lock_saw_dip
        profit_lock_armed = False
        profit_lock_eq = 0.0
        profit_lock_saw_dip = False
        nonlocal major_block_day
        major_block_day = None

    def day_sl_cap_blocks() -> bool:
        nonlocal n_skip_day_sl_cap
        if day_sl_cap <= 0 or day_sl_count < day_sl_cap:
            return False
        n_skip_day_sl_cap += 1
        return True

    def process_day_melt(now_ts: int, day: str) -> bool:
        nonlocal day_melted, n_day_melt, n_day_melt_unfreeze
        nonlocal n_melt_flat_legs, n_melt_flat_events, day_peak_mtm
        if melt_frac <= 0:
            return False
        mtm = float(mtm_eq(now_ts))
        if mtm > day_peak_mtm:
            day_peak_mtm = mtm
        peak = float(day_peak_mtm)
        melt_line = peak * (1.0 - melt_frac)
        if not day_melted and peak > 0:
            if mtm <= melt_line:
                day_melted = True
                n_day_melt += 1
                if melt_on_trigger in {"half_flat", "full_flat"} and open_legs:
                    n_melt_flat_events += 1
                    half = melt_on_trigger == "half_flat"
                    items: list[tuple[float, str, Leg6]] = []
                    for inst, leg in open_legs.items():
                        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
                        real = _real_inst(inst, leg)
                        row = (maps.get(real) or {}).get(hour_ts)
                        try:
                            o_h = float(row[1]) if row else leg.o
                        except Exception:
                            o_h = leg.o
                        last = fill_px(real, o_h, now_ts, fetch=False)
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
                        real = _real_inst(inst, leg)
                        px = fill_px(real, float(leg.o), int(now_ts))
                        if px <= 0:
                            row = (maps.get(real) or {}).get(int(now_ts))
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
        """Block (and optionally flatten) when mtm drawdown from peak >= frac.

        Critical: if we are flat in cash below the trip line, ratchet ``peak``
        down to current equity and disarm — otherwise a one-time 25% dip from
        ATH permanently freezes new entries for the rest of the window.
        """
        nonlocal peak_dd_armed, peak_dd_trip_eq, n_peak_dd, n_peak_dd_flat_legs
        nonlocal n_peak_dd_ratchet, peak
        if peak_dd_f <= 0:
            return False
        mtm = float(mtm_eq(now_ts))
        mark_dd(mtm)
        if peak <= 0:
            return False
        # Flat cash: never stay locked — reset peak base to current book.
        if not open_legs:
            if peak_dd_armed:
                peak = float(mtm)
                peak_dd_armed = False
                peak_dd_trip_eq = 0.0
                n_peak_dd_ratchet += 1
            return False
        line = float(peak) * (1.0 - peak_dd_f)
        if mtm <= line:
            if not peak_dd_armed:
                peak_dd_armed = True
                peak_dd_trip_eq = float(mtm)
                n_peak_dd += 1
                if peak_dd_flat_on and open_legs:
                    n_before = len(open_legs)
                    flat_open_legs(day, int(now_ts))
                    n_peak_dd_flat_legs += max(0, n_before - len(open_legs))
                    # Flattened → ratchet immediately so next hour can re-enter.
                    if not open_legs:
                        peak = float(mtm_eq(now_ts))
                        peak_dd_armed = False
                        peak_dd_trip_eq = 0.0
                        n_peak_dd_ratchet += 1
            return False
        peak_dd_armed = False
        peak_dd_trip_eq = 0.0
        return False

    def peak_dd_blocks(now_ts: int, day: str) -> bool:
        nonlocal n_skip_peak_dd
        if process_peak_dd(now_ts, day):
            return True
        if peak_dd_armed:
            n_skip_peak_dd += 1
            return True
        return False

    def process_profit_lock(now_ts: int) -> None:
        """Arm on day profit >= frac; unlock after dip when mtm recovers to lock_eq."""
        nonlocal profit_lock_armed, profit_lock_eq, profit_lock_saw_dip
        nonlocal n_profit_lock, n_profit_lock_unlock
        if profit_lock_f <= 0:
            return
        mtm = float(mtm_eq(now_ts))
        base = float(day_start_mtm or 0.0)
        if base <= 0:
            return
        if not profit_lock_armed:
            if (mtm / base - 1.0) >= profit_lock_f:
                profit_lock_armed = True
                profit_lock_eq = float(mtm)
                profit_lock_saw_dip = False
                n_profit_lock += 1
            return
        if mtm < float(profit_lock_eq) - 1e-9:
            profit_lock_saw_dip = True
            return
        if profit_lock_saw_dip and mtm >= float(profit_lock_eq) - 1e-9:
            profit_lock_armed = False
            profit_lock_eq = 0.0
            profit_lock_saw_dip = False
            n_profit_lock_unlock += 1

    def profit_lock_blocks(now_ts: int) -> bool:
        nonlocal n_skip_profit_lock
        process_profit_lock(now_ts)
        if profit_lock_armed:
            n_skip_profit_lock += 1
            return True
        return False

    def flat_open_legs(
        day: str, hit_ts: int, *, skip_inst: str | None = None, reason: str = "consec_flat"
    ) -> None:
        nonlocal n_consec_flat, n_flat_legs
        if not open_legs:
            return
        n_consec_flat += 1
        for inst, leg in list(open_legs.items()):
            if skip_inst and inst == skip_inst:
                continue
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(hit_ts))
            if px <= 0:
                row = (maps.get(real) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            open_legs.pop(inst, None)
            ret = _leg_px_ret(leg, px)
            if close_leg(leg, ret, str(reason or "consec_flat"), day, hit_ts=int(hit_ts)):
                return
            n_flat_legs += 1

    def majors_board_rank_up(rets: dict) -> bool:
        thr = float(skip_major_up or 0)
        if thr <= 0 or not rets:
            return False
        btc = rets.get("BTC-USDT-SWAP")
        eth = rets.get("ETH-USDT-SWAP")
        sol = rets.get("SOL-USDT-SWAP")
        mode = str(skip_major_mode or "both").strip().lower()
        if mode == "btc":
            return btc is not None and float(btc) > thr
        if mode == "eth":
            return eth is not None and float(eth) > thr
        if mode == "sol":
            return sol is not None and float(sol) > thr
        if mode == "either":
            return (
                (btc is not None and float(btc) > thr)
                or (eth is not None and float(eth) > thr)
                or (sol is not None and float(sol) > thr)
            )
        return (
            btc is not None
            and eth is not None
            and float(btc) > thr
            and float(eth) > thr
        )

    def _bj_day_first_open(inst: str, day: str) -> float | None:
        key = (day, inst)
        hit = bj_day_open_px.get(key)
        if hit is not None:
            return float(hit) if hit > 0 else None
        try:
            dt0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=bt.BJ)
            # Session day open = BJ midnight(day) + day_shift（12 → 北京 12 点开盘）。
            t0 = int(dt0.timestamp() * 1000) + bj_day_shift_h_v * int(bt.HOUR_MS)
        except Exception:
            bj_day_open_px[key] = 0.0
            return None
        # 细轨：BJ 日开 = 日切后首根 1m/1s open（短窗拉）
        if majors_maps_v is not None and (
            inst in majors_maps_v or inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")
        ):
            px = _day_open_px_1m(inst, t0) if fine_use_1m else _day_open_px_1s(inst, t0)
            bj_day_open_px[key] = px
            return px if px > 0 else None
        use_m = (
            majors_maps_v.get(inst)
            if majors_maps_v is not None and inst in majors_maps_v
            else None
        )
        m = use_m if use_m is not None else (maps.get(inst) or {})
        step = majors_bar_ms_v if use_m is not None else bt.HOUR_MS
        t1 = t0 + bt.DAY_MS
        px = 0.0
        for t in range(t0, t1, step):
            row = m.get(int(t))
            if row and float(row[1]) > 0:
                px = float(row[1])
                break
        bj_day_open_px[key] = px
        return px if px > 0 else None

    def _day_open_px_1m(inst: str, day_t0_ms: int) -> float:
        """BJ day first 1m open near midnight; disk then HTTP. Living 基线1m."""
        if intrabar is None:
            raise RuntimeError(f"基线1m day_open needs IntraBar for {inst}")
        t0 = int(day_t0_ms)
        for do_fetch in (False, True):
            for span in (600_000, 3_600_000):
                rows = intrabar._window_rows(
                    inst, "1m", t0, t0 + span, fetch=bool(do_fetch)
                )
                if not rows:
                    continue
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                        o = float(r[1])
                    except Exception:
                        continue
                    if rt + 60_000 <= t0:
                        continue
                    if rt >= t0 and o > 0:
                        return o
        raise RuntimeError(f"基线1m missing day_open 1m {inst} @{t0}")

    def _day_open_px_1s(inst: str, day_t0_ms: int) -> float:
        """BJ day first 1s open near midnight; HTTP short window only.

        If OKX 1s history is gone (older months), use first 1m open of BJ day
        (same :00 open as the minute bucket — not 1H).
        """
        if intrabar is None:
            raise RuntimeError(f"基线1s day_open needs IntraBar for {inst}")
        t0 = int(day_t0_ms)
        from bt_intrabar import allow_1s_hist

        # Real 1s from 2026-05-01; before that skip HTTP (empty/fake). No 100d cap.
        try_1s = allow_1s_hist(t0)
        if try_1s:
            for span in (180_000, 600_000, 1_800_000):
                rows = intrabar._window_rows(inst, "1s", t0, t0 + span, fetch=True)
                if not rows:
                    continue
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                        o = float(r[1])
                    except Exception:
                        continue
                    if rt + 1_000 <= t0:
                        continue
                    if rt >= t0 and o > 0:
                        return o
        # 1s hist miss → 1m open at/after BJ midnight (disk first, then HTTP)
        for do_fetch in (False, True):
            for span in (600_000, 3_600_000):
                rows = intrabar._window_rows(
                    inst, "1m", t0, t0 + span, fetch=bool(do_fetch)
                )
                if not rows:
                    continue
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                        o = float(r[1])
                    except Exception:
                        continue
                    if rt + 60_000 <= t0:
                        continue
                    if rt >= t0 and o > 0:
                        return o
        raise RuntimeError(f"基线1s missing day_open 1s/1m {inst} @{t0}")

    def _ensure_majors_1m_range(inst: str, after_ms: int, before_ms: int) -> None:
        """Deprecated on 1s track — kept as no-op for call-site safety."""
        return

    def _major_px_now(inst: str, now_ts: int) -> float:
        # 细轨主流现价：每分钟已收盘 1m 一次。1s 只留给同根双触下钻，不用于主流。
        if majors_maps_v is not None:
            if inst not in majors_maps_v:
                return 0.0
            return float(_px_1m_mark(inst, int(now_ts)) or 0.0)

        # 基线1H：主流现价只用 1H maps，禁止 fill_px → IntraBar 1m
        # legacy_ac24_px：小时内走 fill_px（1m 或上根 1H close），对齐 ac24fill
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        row = (maps.get(inst) or {}).get(hour_ts)
        o = float(row[1]) if row and float(row[1]) > 0 else 0.0
        if o <= 0:
            return 0.0
        # Hour fully elapsed → 1H close
        if int(now_ts) >= int(hour_ts) + bt.HOUR_MS - 1 and row:
            try:
                c = float(row[4])
                if c > 0:
                    return c
            except Exception:
                pass
            return o
        # At/near hour open → open
        if int(now_ts) <= int(hour_ts) + 1:
            return o
        if legacy_px_on:
            return float(fill_px(inst, o, int(now_ts), fetch=False) or 0.0)
        # Mid-hour (1H-only): last completed 1H close, else this hour open
        prev = (maps.get(inst) or {}).get(int(hour_ts) - bt.HOUR_MS)
        if prev:
            try:
                c = float(prev[4])
                if c > 0:
                    return c
            except Exception:
                pass
        return o

    _fine_px_memo: dict[tuple[str, int], float] = {}
    _px_1m_minute: dict[tuple[str, int], float] = {}

    def _px_1m_mark(inst: str, now_ts: int) -> float:
        """主流现价 / 脱钩：这一分钟只取一次已收盘 1m，不拉 1s。"""
        if intrabar is None:
            raise RuntimeError(f"1m mark needs IntraBar for {inst} @ {now_ts}")
        ts = int(now_ts)
        minute = (ts // 60_000) * 60_000
        mk = (inst, minute)
        hit = _px_1m_minute.get(mk)
        if hit is not None and hit > 0:
            return hit
        hour_ts = (ts // bt.HOUR_MS) * bt.HOUR_MS
        px = 0.0
        if ts <= int(hour_ts) + 1:
            row = (maps.get(inst) or {}).get(int(hour_ts))
            if row:
                try:
                    o = float(row[1])
                    if o > 0:
                        px = o
                except Exception:
                    px = 0.0
        if px <= 0:
            px = float(
                intrabar.last_px(
                    inst,
                    ts,
                    maps,
                    fetch=True,
                    prefer=("1m",),
                    allow_maps_fallback=False,
                )
                or 0.0
            )
        if px <= 0:
            px = float(
                intrabar.last_px(
                    inst,
                    int(hour_ts),
                    maps,
                    fetch=True,
                    prefer=("1m",),
                    allow_maps_fallback=False,
                )
                or 0.0
            )
        if px <= 0:
            row = (maps.get(inst) or {}).get(int(hour_ts))
            if row:
                try:
                    o = float(row[1])
                    if o > 0:
                        px = o
                except Exception:
                    pass
        if px <= 0:
            raise RuntimeError(f"1m mark missing {inst} @{ts}")
        _px_1m_minute[mk] = px
        return px

    def _fine_px_now(inst: str, now_ts: int) -> float:
        """细轨现价：基线1m→1m last；附录1s→1s last。禁止回落 1H（整点除外用当根 open）。"""
        if intrabar is None:
            raise RuntimeError(f"细轨 needs IntraBar for {inst} @ {now_ts}")
        ts = int(now_ts)
        mk = (inst, ts, 1 if fine_use_1m else 0)
        hit = _fine_px_memo.get(mk)
        if hit is not None and hit > 0:
            return hit
        if fine_use_1m:
            hour_ts = (ts // bt.HOUR_MS) * bt.HOUR_MS
            # 整点：尚无已收盘 1m → 用当根 1H open（因果可知）
            if ts <= int(hour_ts) + 1:
                row = (maps.get(inst) or {}).get(int(hour_ts))
                if row:
                    try:
                        o = float(row[1])
                        if o > 0:
                            _fine_px_memo[mk] = o
                            return o
                    except Exception:
                        pass
            px = float(
                intrabar.last_px(
                    inst,
                    ts,
                    maps,
                    fetch=True,
                    prefer=("1m",),
                    allow_maps_fallback=False,
                )
                or 0.0
            )
            if px <= 0:
                # 小时初：回看上一小时末已收 1m（t=hour_ts 时 last 根在 prev hour）
                px = float(
                    intrabar.last_px(
                        inst,
                        int(hour_ts),
                        maps,
                        fetch=True,
                        prefer=("1m",),
                        allow_maps_fallback=False,
                    )
                    or 0.0
                )
            if px <= 0:
                row = (maps.get(inst) or {}).get(int(hour_ts))
                if row:
                    try:
                        o = float(row[1])
                        if o > 0:
                            px = o
                    except Exception:
                        pass
            if px <= 0:
                raise RuntimeError(f"基线1m missing 1m last {inst} @{ts}")
        else:
            px = float(intrabar.last_px_1s(inst, ts, fetch=True) or 0.0)
            if px <= 0:
                px = float(intrabar.last_px_1s(inst, ts, fetch=True) or 0.0)
            if px <= 0:
                raise RuntimeError(f"基线1s missing 1s last {inst} @{ts}")
        _fine_px_memo[mk] = px
        return px

    def _inst_day_ret(inst: str, now_ts: int, day_s: str | None = None) -> float | None:
        ds = day_s or _bj_day_str(int(now_ts))
        o0 = _bj_day_first_open(inst, ds)
        px = _major_px_now(inst, int(now_ts))
        if o0 is None or float(o0) <= 0 or not px or float(px) <= 0:
            return None
        return float(px) / float(o0) - 1.0

    def _majors_day_ret(now_ts: int, day_s: str | None = None) -> float | None:
        """Composite majors ret vs BJ day-open (mean of available BTC/ETH/SOL)."""
        ds = day_s or _bj_day_str(int(now_ts))
        b = _inst_day_ret("BTC-USDT-SWAP", int(now_ts), ds)
        e = _inst_day_ret("ETH-USDT-SWAP", int(now_ts), ds)
        s = _inst_day_ret("SOL-USDT-SWAP", int(now_ts), ds)
        xs = [float(x) for x in (b, e, s) if x is not None]
        if not xs:
            return None
        return sum(xs) / len(xs)

    def _majors_thr_long(thr: float, now_ts: int, day_s: str | None = None) -> bool:
        """True if ≥2 of {BTC,ETH,SOL} confirm long past +thr."""
        if thr <= 0:
            return False
        ds = day_s or _bj_day_str(int(now_ts))
        b = _inst_day_ret("BTC-USDT-SWAP", int(now_ts), ds)
        e = _inst_day_ret("ETH-USDT-SWAP", int(now_ts), ds)
        s = _inst_day_ret("SOL-USDT-SWAP", int(now_ts), ds)
        oks = [
            float(r) >= thr - 1e-15
            for r in (b, e, s)
            if r is not None
        ]
        return sum(1 for o in oks if o) >= 2

    def _majors_thr_short(thr: float, now_ts: int, day_s: str | None = None) -> bool:
        """True if ≥2 of {BTC,ETH,SOL} confirm short past −thr."""
        if thr <= 0:
            return False
        ds = day_s or _bj_day_str(int(now_ts))
        b = _inst_day_ret("BTC-USDT-SWAP", int(now_ts), ds)
        e = _inst_day_ret("ETH-USDT-SWAP", int(now_ts), ds)
        s = _inst_day_ret("SOL-USDT-SWAP", int(now_ts), ds)
        oks = [
            float(r) <= -thr + 1e-15
            for r in (b, e, s)
            if r is not None
        ]
        return sum(1 for o in oks if o) >= 2

    def _major_ret_now(inst: str, now_ts: int, rets_open24: dict | None) -> float | None:
        if major_ref == "board_rank":
            if not rets_open24:
                return None
            v = rets_open24.get(inst)
            return float(v) if v is not None else None
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        if major_ref == "open4h":
            m = maps.get(inst) or {}
            row = m.get(hour_ts)
            prev = m.get(hour_ts - 4 * bt.HOUR_MS)
            if not row or not prev:
                return None
            a, b = float(prev[1]), float(row[1])
            if a <= 0 or b <= 0:
                return None
            return b / a - 1.0
        # day_open: BJ calendar day first open → now
        day = _bj_day_str(int(now_ts))
        o0 = _bj_day_first_open(inst, day)
        if o0 is None or o0 <= 0:
            return None
        px = _major_px_now(inst, int(now_ts))
        if px <= 0:
            return None
        return px / float(o0) - 1.0

    def majors_up_now(now_ts: int, rets_open24: dict | None = None) -> bool:
        thr = float(skip_major_up or 0)
        if major_reclaim_on:
            # 收回 BJ 日开：默认 ret>0；若 skip_major_up>0 则要求至少涨过该阈
            # （防 9/14 类微穿日开误触；0.5% 可挡微穿、仍早于旧 1% 闸）
            thr = float(skip_major_up or 0)
        elif thr <= 0:
            return False
        if major_ref == "board_rank" and not major_reclaim_on:
            return majors_board_rank_up(rets_open24 or {})
        btc = _major_ret_now("BTC-USDT-SWAP", int(now_ts), rets_open24)
        eth = _major_ret_now("ETH-USDT-SWAP", int(now_ts), rets_open24)
        sol = _major_ret_now("SOL-USDT-SWAP", int(now_ts), rets_open24)
        mode = str(skip_major_mode or "both").strip().lower()
        if mode == "btc":
            return btc is not None and float(btc) > thr
        if mode == "eth":
            return eth is not None and float(eth) > thr
        if mode == "sol":
            return sol is not None and float(sol) > thr
        if mode == "either":
            return (
                (btc is not None and float(btc) > thr)
                or (eth is not None and float(eth) > thr)
                or (sol is not None and float(sol) > thr)
            )
        return (
            btc is not None
            and eth is not None
            and float(btc) > thr
            and float(eth) > thr
        )

    def _update_reclaim_hold_streak(now_ts: int, day: str, rets_open24: dict | None = None) -> None:
        """Count consecutive BJ hours with majors_up; reset when down."""
        nonlocal major_reclaim_above_streak, major_reclaim_streak_day, major_reclaim_streak_hour
        if major_reclaim_hold_h_v <= 0:
            return
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        if major_reclaim_streak_day != day:
            major_reclaim_above_streak = 0
            major_reclaim_streak_day = day
            major_reclaim_streak_hour = None
        if major_reclaim_streak_hour == hour_ts:
            return
        major_reclaim_streak_hour = hour_ts
        if majors_up_now(int(now_ts), rets_open24):
            major_reclaim_above_streak += 1
        else:
            major_reclaim_above_streak = 0

    def majors_reclaim_confirmed(now_ts: int, day: str, rets_open24: dict | None = None) -> bool:
        """majors_up, optionally after hold_h consecutive hours above."""
        nonlocal n_skip_reclaim_hold
        if not majors_up_now(int(now_ts), rets_open24):
            if major_reclaim_hold_h_v > 0:
                _update_reclaim_hold_streak(int(now_ts), day, rets_open24)
            return False
        if major_reclaim_hold_h_v <= 0:
            return True
        _update_reclaim_hold_streak(int(now_ts), day, rets_open24)
        need = max(1, int(round(major_reclaim_hold_h_v)))
        if major_reclaim_above_streak >= need:
            return True
        n_skip_reclaim_hold += 1
        return False

    def _majors_peak_ret_now(now_ts: int, rets_open24: dict | None = None) -> float | None:
        btc = _major_ret_now("BTC-USDT-SWAP", int(now_ts), rets_open24)
        eth = _major_ret_now("ETH-USDT-SWAP", int(now_ts), rets_open24)
        mode = major_peak_fade_mode_v
        if mode == "btc":
            return float(btc) if btc is not None else None
        if mode == "either":
            vals = [float(x) for x in (btc, eth) if x is not None]
            return max(vals) if vals else None
        # both: require both; use min so fade needs both to have peaked together
        if btc is None or eth is None:
            return None
        return min(float(btc), float(eth))

    def shorts_blocked_by_major(now_ts: int, day: str, rets_open24: dict | None = None) -> bool:
        """Skip/flat shorts if majors up now, or sticky block already armed today."""
        nonlocal major_block_day, n_skip_major_sticky
        if not major_gate_on:
            return False
        if major_sticky_on and major_block_day == day:
            n_skip_major_sticky += 1
            return True
        # With reclaim_hold_h: only block/flat after confirmed hold (anti fake-reclaim).
        up = (
            majors_reclaim_confirmed(int(now_ts), day, rets_open24)
            if major_reclaim_hold_h_v > 0
            else majors_up_now(int(now_ts), rets_open24)
        )
        if up:
            if major_sticky_on:
                major_block_day = day
            return True
        return False

    def flat_open_shorts(
        day: str,
        hit_ts: int,
        *,
        reason: str = "major_flat",
        keep_profit: bool = False,
    ) -> int:
        """Flatten open short legs only. keep_profit → skip ret>=0. Returns closed count."""
        n_closed = 0
        for inst, leg in list(open_legs.items()):
            if str(getattr(leg, "side", "short") or "short").lower() != "short":
                continue
            real = _real_inst(inst, leg)
            px_anchor = float(leg.o)
            if major_flat_poll_on and str(reason) == "major_flat":
                hour_ts = (int(hit_ts) // bt.HOUR_MS) * bt.HOUR_MS
                row_h = (maps.get(real) or {}).get(int(hour_ts))
                if row_h:
                    try:
                        o_h = float(row_h[1])
                    except Exception:
                        o_h = 0.0
                    if o_h > 0:
                        px_anchor = o_h
            px = fill_px(real, px_anchor, int(hit_ts))
            if px <= 0:
                row = (maps.get(real) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            ret = _leg_px_ret(leg, px)
            if keep_profit and ret >= 0:
                continue
            open_legs.pop(inst, None)
            if close_leg(leg, ret, reason, day, hit_ts=int(hit_ts)):
                return n_closed + 1
            n_closed += 1
        return n_closed

    def flat_open_losses(day: str, hit_ts: int, *, reason: str = "bj_open_flat_loss") -> int:
        """Flatten only underwater legs (px_ret < 0). Winners kept. Returns closed count."""
        n_closed = 0
        for inst, leg in list(open_legs.items()):
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(hit_ts))
            if px <= 0:
                row = (maps.get(real) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            ret = _leg_px_ret(leg, px)
            if ret >= 0:
                continue
            open_legs.pop(inst, None)
            if close_leg(leg, ret, reason, day, hit_ts=int(hit_ts)):
                return n_closed + 1
            n_closed += 1
        return n_closed

    def flat_open_longs(day: str, hit_ts: int, *, reason: str = "ma5_flip") -> int:
        """Flatten open long legs only. Returns closed count."""
        n_closed = 0
        for inst, leg in list(open_legs.items()):
            if str(getattr(leg, "side", "short") or "short").lower() != "long":
                continue
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(hit_ts))
            if px <= 0:
                row = (maps.get(real) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            open_legs.pop(inst, None)
            ret = _leg_px_ret(leg, px)
            if close_leg(leg, ret, reason, day, hit_ts=int(hit_ts)):
                return n_closed + 1
            n_closed += 1
        return n_closed

    def maybe_split_lock_flat(day: str, hit_ts: int) -> None:
        """On hedge_split*_flat lock: flatten opposite once, free slots for locked side."""
        nonlocal hedge_split_pending_flat, n_hedge_split_flat_legs
        if not hedge_split_pending_flat:
            return
        if hedge_split_locked_side not in ("long", "short"):
            hedge_split_pending_flat = False
            return
        n_before = len(open_legs)
        if hedge_split_locked_side == "long":
            flat_open_shorts(day, int(hit_ts), reason="split_lock_flat")
        else:
            flat_open_longs(day, int(hit_ts), reason="split_lock_flat")
        n_hedge_split_flat_legs += max(0, n_before - len(open_legs))
        hedge_split_pending_flat = False

    def maybe_hedge_band_step(day: str, hit_ts: int) -> None:
        """S0/S1/S2/SS band vs BJ day-open (+ optional from-day-low / wait).

        Default S0=short. Wait modes (_wt*): S0=no entries until soft up or -soft down.
        SS=confirmed short (sticky until long soft). S2 hard sticky when policy=hs.
        """
        nonlocal hedge_band_state, last_hedge_flow_side, hedge_band_day_low
        nonlocal n_hedge_band_s1, n_hedge_band_s2, n_hedge_band_ss, n_hedge_band_revert
        nonlocal n_hedge_band_flat_short, n_hedge_band_flat_long, n_hedge_band_s1_from_low
        if day_flow not in _band_modes:
            return
        soft = float(day_flow_thr)
        hard = float(day_flow_hard_thr)
        fl_thr = float(day_flow_from_low)
        if soft <= 0:
            return
        use_fl = fl_thr > 0
        wait = bool(band_wait_mode)
        if any(
            day_flow.endswith(s)
            for s in ("_hs", "_flhs", "_wths", "_flwths")
        ):
            policy = "hs"
        elif day_flow.endswith("_hy"):
            policy = "hy"
        else:
            policy = "basic"
        soft_exit = soft - 0.002 if policy == "hy" else soft
        soft_exit = max(0.0, float(soft_exit))
        ts = int(hit_ts)
        if ts <= 0:
            return
        day_s = _bj_day_str(ts)
        cur = _majors_day_ret(ts, day_s)
        if cur is None:
            return
        cur = float(cur)
        # from_low still tracks BTC path (optional OR into soft_on)
        o0 = _bj_day_first_open("BTC-USDT-SWAP", day_s)
        px = _major_px_now("BTC-USDT-SWAP", ts)
        hour_ts = (ts // bt.HOUR_MS) * bt.HOUR_MS
        try:
            dt0 = datetime.strptime(day_s, "%Y-%m-%d").replace(tzinfo=bt.BJ)
            t0 = int(dt0.timestamp() * 1000)
        except Exception:
            t0 = hour_ts
        m = maps.get("BTC-USDT-SWAP") or {}
        lo = hedge_band_day_low
        for t in range(t0, hour_ts, bt.HOUR_MS):
            row = m.get(int(t))
            if row and float(row[3]) > 0:
                lv = float(row[3])
                lo = lv if lo is None else min(float(lo), lv)
        row_h = m.get(int(hour_ts))
        o_h = float(row_h[1]) if row_h and float(row_h[1]) > 0 else 0.0
        btc_px = float(px) if px and float(px) > 0 else 0.0
        for v in (o_h, btc_px):
            if v > 0:
                lo = v if lo is None else min(float(lo), v)
        if lo is not None and float(lo) > 0:
            hedge_band_day_low = float(lo)
        fl_ret = (btc_px / float(lo) - 1.0) if lo and float(lo) > 0 and btc_px > 0 else None

        def soft_on() -> bool:
            if _majors_thr_long(soft, ts, day_s):
                return True
            if use_fl and fl_ret is not None and fl_ret >= fl_thr - 1e-15 and cur >= 0.0:
                return True
            return False

        def soft_hold() -> bool:
            if policy == "hy":
                if _majors_thr_long(soft_exit, ts, day_s):
                    return True
                if use_fl and fl_ret is not None and fl_ret >= fl_thr - 1e-15 and cur >= 0.0:
                    return True
                return False
            return soft_on()

        prev = str(hedge_band_state or "S0")
        nxt = prev
        via_fl = False
        if prev == "S0":
            if _majors_thr_long(hard, ts, day_s):
                nxt = "S2"
            elif soft_on():
                nxt = "S1"
                via_fl = use_fl and not _majors_thr_long(soft, ts, day_s)
            elif wait and _majors_thr_short(soft, ts, day_s):
                nxt = "SS"
            # non-wait: S0 stays short (no state change needed)
        elif prev == "SS":
            if _majors_thr_long(hard, ts, day_s):
                nxt = "S2"
            elif soft_on():
                nxt = "S1"
                via_fl = use_fl and not _majors_thr_long(soft, ts, day_s)
            elif wait:
                # Exit confirmed-short early when any major reclaims day-open
                b_r = _inst_day_ret("BTC-USDT-SWAP", ts, day_s)
                e_r = _inst_day_ret("ETH-USDT-SWAP", ts, day_s)
                s_r = _inst_day_ret("SOL-USDT-SWAP", ts, day_s)
                if (
                    (b_r is not None and float(b_r) >= 0.0 - 1e-15)
                    or (e_r is not None and float(e_r) >= 0.0 - 1e-15)
                    or (s_r is not None and float(s_r) >= 0.0 - 1e-15)
                ):
                    nxt = "S0"
            # else sticky short until long soft / day cut
        elif prev == "S1":
            if _majors_thr_long(hard, ts, day_s):
                nxt = "S2"
            elif policy == "hy":
                if not soft_hold():
                    nxt = "S0"
            elif _majors_thr_short(soft, ts, day_s):
                # basic/hs sticky: mirror hedge_day_open — only flip short at −soft.
                # (Old basic exited on soft fade while still green → chopped winners.)
                nxt = "S0"
            # else stay S1 (incl. soft fade 0..soft: keep long)
        elif prev == "S2":
            if policy == "hs":
                pass  # sticky hard long until BJ day cut
            elif policy == "hy":
                if cur < 0.0 - 1e-15:
                    nxt = "S0"
            elif _majors_thr_short(soft, ts, day_s):
                nxt = "S0"
            # else stay S2 (hard fade back through soft still long until −soft)
        # After S1→S0 in wait mode, same bar may immediately SS if deep red
        if nxt == "S0" and wait and prev in ("S1", "S2") and _majors_thr_short(soft, ts, day_s):
            nxt = "SS"
        if nxt == prev:
            return
        hedge_band_state = nxt
        if nxt == "SS" and prev != "SS":
            n_hedge_band_ss += 1
            n = flat_open_longs(day, ts, reason="band_short_confirm")
            n_hedge_band_flat_long += int(n)
            last_hedge_flow_side = "short"
        elif nxt == "S1" and prev in ("S0", "SS"):
            n_hedge_band_s1 += 1
            if via_fl:
                n_hedge_band_s1_from_low += 1
            # Prefer long: reclaim underwater shorts (force flip vs last side).
            last_hedge_flow_side = "short"
            maybe_hedge_flip_reclaim("long", day, ts)
            last_hedge_flow_side = "long"
            if prev == "SS":
                n = flat_open_shorts(day, ts, reason="band_hard_flat")
                n_hedge_band_flat_short += int(n)
        elif nxt == "S2":
            n_hedge_band_s2 += 1
            n = flat_open_shorts(day, ts, reason="band_hard_flat")
            n_hedge_band_flat_short += int(n)
            last_hedge_flow_side = "long"
        elif nxt == "S0" and prev in ("S1", "S2", "SS"):
            n_hedge_band_revert += 1
            if prev in ("S1", "S2"):
                n = flat_open_longs(day, ts, reason="band_revert_flat")
                n_hedge_band_flat_long += int(n)
            if prev == "SS":
                n = flat_open_shorts(day, ts, reason="band_ss_reclaim_flat")
                n_hedge_band_flat_short += int(n)
            last_hedge_flow_side = "short"

    def maybe_hedge_flip_reclaim(want_side: str, day: str, hit_ts: int) -> None:
        """On day_flow side flip: free slots by closing oldest *losing* opposite legs.

        Only flatten underwater opposite (px_ret < 0). Winning opposite legs stay.
        need = max(0, hedge_flip_free_n - free); if not enough losers, reclaim less.
        hedge_flip_flat_all_losers: close every underwater opposite leg, even when
        free slots already exist.
        """
        nonlocal last_hedge_flow_side, n_hedge_flip_flat, n_hedge_flip_flat_legs
        if hedge_flip_free_n <= 0 and not hedge_flip_flat_all_losers_on:
            return
        want = "long" if str(want_side).lower() == "long" else "short"
        if last_hedge_flow_side is None:
            last_hedge_flow_side = want
            return
        if last_hedge_flow_side == want:
            return
        opp = "short" if want == "long" else "long"
        free = max(0, int(max_slots) - len(open_legs))
        need = max(0, int(hedge_flip_free_n) - free)
        if need <= 0 and not hedge_flip_flat_all_losers_on:
            last_hedge_flow_side = want
            return
        losers: list[tuple[str, Leg6, float, float]] = []
        for inst, leg in open_legs.items():
            if str(getattr(leg, "side", "short") or "short").lower() != opp:
                continue
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(hit_ts))
            if px <= 0:
                row = (maps.get(real) or {}).get(int(hit_ts))
                if row:
                    px = float(row[1])
            if px <= 0:
                continue
            ret = _leg_px_ret(leg, px)
            if float(ret) >= 0:
                continue  # keep winners
            losers.append((inst, leg, float(px), float(ret)))
        losers.sort(key=lambda x: int(x[1].entry_ts))
        take = losers if hedge_flip_flat_all_losers_on else losers[:need]
        n_closed = 0
        for inst, leg, px, ret in take:
            open_legs.pop(inst, None)
            if close_leg(leg, ret, "hedge_flip_flat", day, hit_ts=int(hit_ts)):
                n_closed += 1
                break
            n_closed += 1
        if n_closed > 0:
            n_hedge_flip_flat += 1
            n_hedge_flip_flat_legs += n_closed
        last_hedge_flow_side = want

    def maybe_ma5_flip_flat(day: str, now_ts: int, jobs: list[tuple[str, int]]) -> None:
        """4H MA5 slope flip: long job → 平空; short job → 平多 (腾仓位)."""
        nonlocal n_ma5_flip_flat, n_ma5_flip_flat_legs
        if day_flow != "ma5_slope_side" or not jobs:
            return
        want = str(jobs[0][0] or "").lower()
        if want == "long":
            n = flat_open_shorts(day, int(now_ts), reason="ma5_flip")
        elif want == "short":
            n = flat_open_longs(day, int(now_ts), reason="ma5_flip")
        else:
            return
        if n > 0:
            n_ma5_flip_flat += 1
            n_ma5_flip_flat_legs += int(n)

    def maybe_flat_shorts_major_up(now_ts: int, day: str) -> None:
        """If majors already up (or sticky), flatten residual shorts."""
        nonlocal n_major_flat, n_major_flat_legs, major_block_day, major_reclaim_hit_day
        nonlocal n_skip_major_flat_btc, major_flat_short_cool_until
        if not flat_short_major_on:
            return
        # ugs/uls：冻榜开空当日 — 禁止 majors_up 平空
        if major_up_pol.kind in {"ugs", "uls"} and day_up_freeze_day == day:
            return
        if not open_legs:
            # Still arm sticky if majors up, so later hours stay blocked.
            if major_sticky_on and major_gate_on:
                rets24 = None
                if major_ref == "board_rank":
                    board = board_for_fill(int(now_ts))
                    rets24 = dict(board.get("rets") or {})
                if majors_up_now(int(now_ts), rets24):
                    major_block_day = day
                    major_reclaim_hit_day = day
            return
        rets24 = None
        if major_ref == "board_rank":
            board = board_for_fill(int(now_ts))
            rets24 = dict(board.get("rets") or {})
        if not shorts_blocked_by_major(int(now_ts), day, rets24):
            return
        # 侧向已经是 short 才跳过。不是「翻成多才平」：基线写不成 long。
        if major_flat_only_flow_long_on:
            side_now = str(last_hedge_flow_side or "").lower()
            if side_now == "short":
                return
        # Optional: do not wash out shorts on ETH-only / micro reclaim.
        if major_flat_min_btc_v > 0:
            btc_r = _major_ret_now("BTC-USDT-SWAP", int(now_ts), rets24)
            if btc_r is None or float(btc_r) <= major_flat_min_btc_v:
                n_skip_major_flat_btc += 1
                return
        if majors_up_now(int(now_ts), rets24):
            major_reclaim_hit_day = day
        # shorts_blocked may count sticky skip; only flat if there are shorts
        n_before = sum(
            1
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "short"
        )
        if n_before <= 0:
            return
        n_closed = flat_open_shorts(day, int(now_ts), reason="major_flat")
        if n_closed > 0:
            n_major_flat += 1
            n_major_flat_legs += n_closed
            if major_flat_short_cool_h_v > 0:
                major_flat_short_cool_until = max(
                    int(major_flat_short_cool_until),
                    int(now_ts) + int(major_flat_short_cool_h_v * bt.HOUR_MS),
                )

    def maybe_flat_shorts_soft_major_up(now_ts: int, day: str) -> None:
        """Early flat: majors_thr_long(frac*day_flow_thr) → 平空（绕过 min_btc/flow_long）。"""
        nonlocal n_major_flat_soft, n_major_flat_soft_legs, major_flat_short_cool_until
        nonlocal major_reclaim_hit_day
        if major_flat_soft_thr_frac_v <= 0 or day_flow_thr <= 0:
            return
        if major_up_pol.kind in {"ugs", "uls"} and day_up_freeze_day == day:
            return
        thr_soft = float(major_flat_soft_thr_frac_v) * float(day_flow_thr)
        if thr_soft <= 0:
            return
        if not _majors_thr_long(thr_soft, int(now_ts), day):
            return
        n_before = sum(
            1
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "short"
        )
        if n_before <= 0:
            return
        n_closed = flat_open_shorts(
            day,
            int(now_ts),
            reason="major_flat_soft",
            keep_profit=major_flat_soft_keep_profit_on,
        )
        if n_closed > 0:
            n_major_flat_soft += 1
            n_major_flat_soft_legs += n_closed
            major_reclaim_hit_day = day
            if major_flat_short_cool_h_v > 0:
                major_flat_short_cool_until = max(
                    int(major_flat_short_cool_until),
                    int(now_ts) + int(major_flat_short_cool_h_v * bt.HOUR_MS),
                )

    def maybe_flat_longs_major_reclaim_lost(now_ts: int, day: str) -> None:
        """After reclaim hit today: if majors lose day_open, flatten longs."""
        nonlocal n_major_reclaim_lost_flat, n_major_reclaim_lost_flat_legs, major_reclaim_hit_day
        if not major_reclaim_lost_flat_on:
            return
        rets24 = None
        if major_ref == "board_rank":
            board = board_for_fill(int(now_ts))
            rets24 = dict(board.get("rets") or {})
        thr = float(skip_major_up or 0)
        btc_r = _major_ret_now("BTC-USDT-SWAP", int(now_ts), rets24)
        eth_r = _major_ret_now("ETH-USDT-SWAP", int(now_ts), rets24)
        # Arm hit: gate-up, or BTC/ETH above thr (mode-specific)
        if majors_up_now(int(now_ts), rets24):
            major_reclaim_hit_day = day
        elif major_reclaim_lost_mode_v == "btc" and btc_r is not None and float(btc_r) > thr:
            major_reclaim_hit_day = day
        elif major_reclaim_lost_mode_v == "either_leg" and (
            (btc_r is not None and float(btc_r) > thr)
            or (eth_r is not None and float(eth_r) > thr)
        ):
            major_reclaim_hit_day = day

        if major_reclaim_lost_mode_v == "btc":
            lost = btc_r is not None and float(btc_r) <= thr
        elif major_reclaim_lost_mode_v == "either_leg":
            lost = (btc_r is not None and float(btc_r) <= thr) or (
                eth_r is not None and float(eth_r) <= thr
            )
        else:
            lost = not majors_up_now(int(now_ts), rets24)
        if not lost:
            return
        if major_reclaim_hit_day != day:
            return
        n_long = sum(
            1
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "long"
        )
        if n_long <= 0:
            return
        n_closed = flat_open_longs(day, int(now_ts), reason="major_reclaim_lost")
        if n_closed > 0:
            n_major_reclaim_lost_flat += 1
            n_major_reclaim_lost_flat_legs += int(n_closed)

    def maybe_flat_longs_major_peak_fade(now_ts: int, day: str) -> None:
        """If majors day-open ret peaked then faded by gap, flatten longs (CPI dump)."""
        nonlocal major_day_peak_ret, major_day_peak_day, major_fade_short_day
        nonlocal n_major_peak_fade_flat, n_major_peak_fade_flat_legs, n_skip_major_fade_short
        nonlocal hour_side_regime
        if not major_peak_fade_on or major_peak_fade_gap_v <= 0:
            return
        if major_day_peak_day != day:
            major_day_peak_ret = 0.0
            major_day_peak_day = day
        rets24 = None
        if major_ref == "board_rank":
            board = board_for_fill(int(now_ts))
            rets24 = dict(board.get("rets") or {})
        cur = _majors_peak_ret_now(int(now_ts), rets24)
        if cur is None:
            return
        if float(cur) > float(major_day_peak_ret):
            major_day_peak_ret = float(cur)
        peak = float(major_day_peak_ret)
        if peak < major_peak_fade_arm_v:
            return
        fade = peak - float(cur)
        if fade < major_peak_fade_gap_v:
            return
        if major_peak_fade_force_short_v:
            major_fade_short_day = day
            hour_side_regime = "short"
        n_long = sum(
            1
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "long"
        )
        if n_long <= 0:
            return
        n_closed = flat_open_longs(day, int(now_ts), reason="major_peak_fade")
        if n_closed > 0:
            n_major_peak_fade_flat += 1
            n_major_peak_fade_flat_legs += int(n_closed)

    def _btc_higher_low(now_ts: int) -> bool:
        """Last two *completed* 1H bars: low rising (causal at hour open / mid)."""
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        # completed hours end at hour_ts (current bar still forming if mid)
        t1 = int(hour_ts) - bt.HOUR_MS
        t0 = t1 - bt.HOUR_MS
        if t1 < 0 or t0 < 0:
            return False
        m = maps.get("BTC-USDT-SWAP") or {}
        r0, r1 = m.get(int(t0)), m.get(int(t1))
        if not r0 or not r1:
            return False
        lo0, lo1 = float(r0[3]), float(r1[3])
        if lo0 <= 0 or lo1 <= 0:
            return False
        return lo1 > lo0

    def _btc_first_hour_ret(day: str, now_ts: int) -> float | None:
        """Close/open-1 of BJ day's first 1H bar; None until that hour has completed."""
        try:
            dt0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=bt.BJ)
            t0 = int(dt0.timestamp() * 1000)
        except Exception:
            return None
        if int(now_ts) < t0 + bt.HOUR_MS:
            return None
        row = (maps.get("BTC-USDT-SWAP") or {}).get(int(t0))
        if not row:
            return None
        o = float(row[1])
        c = float(row[4])
        if o <= 0 or c <= 0:
            return None
        return c / o - 1.0

    def _btc_ret_vs_day_open(now_ts: int) -> float | None:
        return _major_ret_now("BTC-USDT-SWAP", int(now_ts), None)

    def bounce_guard_should_flat(now_ts: int, day: str) -> bool:
        """BTC reclaim+HL and (most shorts underwater OR open24 stalled)."""
        if not bounce_guard_on:
            return False
        btc_r = _btc_ret_vs_day_open(int(now_ts))
        if btc_r is None or float(btc_r) <= float(bounce_btc_min):
            return False
        if bounce_need_hl and not _btc_higher_low(int(now_ts)):
            return False
        shorts = [
            leg
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "short"
        ]
        if len(shorts) < 1:
            return False
        n_loss = 0
        n_o24_improve = 0
        float_rets: list[float] = []
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        board = board_for_fill(int(now_ts))
        rets24 = dict(board.get("rets") or {})
        for leg in shorts:
            px = fill_px(leg.inst, float(leg.o), int(now_ts))
            if px <= 0:
                row = (maps.get(leg.inst) or {}).get(hour_ts)
                if row:
                    px = float(row[1])
            if px > 0:
                ret = _leg_px_ret(leg, px)
                float_rets.append(float(ret))
                if ret < 0:
                    n_loss += 1
            cur24 = rets24.get(leg.inst)
            if cur24 is not None and float(cur24) > float(leg.rank_ret):
                n_o24_improve += 1
        if not float_rets:
            return False
        if bounce_min_avg_loss > 0:
            avg = sum(float_rets) / float(len(float_rets))
            if avg > -float(bounce_min_avg_loss):
                return False
        loss_ok = (n_loss / float(len(shorts))) >= float(bounce_loss_frac)
        o24_ok = bounce_or_o24 and (n_o24_improve / float(len(shorts))) >= float(
            bounce_loss_frac
        )
        return bool(loss_ok or o24_ok)

    def maybe_flat_shorts_bounce_guard(now_ts: int, day: str) -> None:
        nonlocal n_bounce_flat, n_bounce_flat_legs, bounce_block_day, n_skip_bounce_guard
        if not bounce_guard_on:
            return
        if bounce_sticky_on and bounce_block_day == day:
            # already armed — keep blocking via pick_targets; optionally flat residuals
            if open_legs and any(
                str(getattr(leg, "side", "short") or "short").lower() == "short"
                for leg in open_legs.values()
            ):
                n_closed = flat_open_shorts(day, int(now_ts), reason="bounce_flat")
                if n_closed > 0:
                    n_bounce_flat += 1
                    n_bounce_flat_legs += n_closed
            return
        if not bounce_guard_should_flat(int(now_ts), day):
            return
        if bounce_sticky_on:
            bounce_block_day = day
        n_before = sum(
            1
            for leg in open_legs.values()
            if str(getattr(leg, "side", "short") or "short").lower() == "short"
        )
        if n_before <= 0:
            return
        n_closed = flat_open_shorts(day, int(now_ts), reason="bounce_flat")
        if n_closed > 0:
            n_bounce_flat += 1
            n_bounce_flat_legs += n_closed

    def _clamp_protect_ret(ret: float) -> float:
        """Forced flats: do not invent extra TP profit. Losses keep the print (no SL floor)."""
        r = float(ret)
        if float(tp or 0) > 0:
            r = min(r, float(tp))
        return r

    def close_leg(
        leg: Leg6,
        ret: float,
        reason: str,
        day: str,
        *,
        hit_ts: int,
        close_margin: float | None = None,
    ) -> bool:
        nonlocal eq, blew, blew_day, n_exit, n_tp, n_sl, n_maxhold, wins, fund_pnl_sum, n_liq, n_near_tp
        nonlocal burst_cool_until, consec_cool_until, consec_sl_streak, day_sl_count, n_day_sl_cap
        nonlocal day_sl_soft_armed, n_day_sl_soft, tp_burst_cool_until
        nonlocal n_day_sl_flat, n_day_sl_flat_legs
        nonlocal pnl_long_sum, pnl_short_sum, n_exit_long, n_exit_short
        nonlocal n_tp_long, n_sl_long, n_tp_short, n_sl_short
        nonlocal n_trail, n_trail_half, n_dead_leg, n_peak_stall, n_mae_dom, n_adverse_vel
        nonlocal n_shallow_mae, n_soft_peak_mae, n_grind_exit, n_soft_grind, n_shallow_stuck, n_ct_shape, n_ake_fast, n_vh_exit, n_park2_exit, n_park4_exit, n_fade3_exit, n_act10_exit, n_wif_exit, n_aave_exit, n_pnut_exit, n_fart_exit, n_bera_exit, n_cap_exit, n_dood_exit, n_plat_exit, n_aixbt_exit
        nonlocal n_div_exit, n_div_exit_legs
        nonlocal major_flat_short_cool_until, n_short_sl_dump_cool
        nonlocal n_bj_flat_loss_short_cool
        nonlocal freeze_long_sl_day, freeze_long_sl_count, n_freeze_long_sl_cool
        nonlocal day_up_dom_ok, thr_no_entry_day
        nonlocal n_skip_bj01_h1_h0div
        if reason in (
            "consec_flat",
            "melt_flat",
            "eod",
            "maxhold",
            "dead_leg",
            "peak_stall",
            "mae_dom",
            "adverse_vel",
            "grind_exit",
            "soft_grind",
            "shallow_stuck",
            "ct_shape",
            "vh_exit",
            "park2_exit",
            "park4_exit",
            "fade3_exit",
            "act10_exit",
            "wif_exit",
            "aave_exit",
            "pnut_exit",
            "fart_exit",
            "bera_exit",
            "cap_exit",
            "dood_exit",
            "plat_exit",
            "aixbt_exit",
            "shallow_mae",
            "soft_peak_mae",
            "ake_fast",
            "major_flat",
            "major_flat_soft",
            "bj_open_flat",
            "bj_open_flat_loss",
            "bj_carry_1h_flat",
            "ma5_flip",
            "bounce_flat",
            "hedge_flip_flat",
            "trail",
            "trail_half",
            "div_exit",
            "sl_sibling",
        ):
            ret = _clamp_protect_ret(ret)
        # SL trigger at price `sl`; book margin loss ≈ book_sl_m (50% @5x → px -10%).
        lv = float(_leg_lever(leg))
        if reason == "sl" and book_sl_m > 0 and lv > 0:
            ret = min(float(ret), -book_sl_m / lv)
        side_l = str(getattr(leg, "side", "short") or "short").lower()
        # IntraBar already embeds exit_slip in ret for sl/trail/tp/liq.
        # Soft/software market flats (live _flatten → market): worsen ret once here.
        _price_slipped = {"sl", "trail", "trail_half", "tp", "liq", "near_tp"}
        if float(slip) > 0 and reason not in _price_slipped:
            r0 = float(ret)
            if side_l == "long":
                ret = (1.0 + r0) * (1.0 - float(slip)) - 1.0
            else:
                # short: px' = px*(1+slip) → ret' = 1-(1-r0)*(1+slip)
                ret = r0 - float(slip) + r0 * float(slip)
        use_m = float(leg.margin) if close_margin is None else max(0.0, float(close_margin))
        notional = use_m * lv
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
        # Live: taker fee both sides. Entry adverse already in leg.o; exit adverse
        # already in ret (IntraBar or soft path above). Do not double-count slip.
        pnl = notional * float(ret) - notional * (bt.FEE * 2) + f_pnl
        if abs(float(pnl)) >= 80.0:
            print(
                f"  [FAT] {leg.inst} {side_l} {reason} pnl={pnl:.1f} ret={float(ret):.4f} "
                f"entry={float(leg.o):.8g} margin={float(use_m):.2f} lv={lv} "
                f"notional={notional:.1f} f_pnl={f_pnl:.2f} hit={hit_ts}",
                flush=True,
            )
        # bj01: long adverse flat during BJ H0 (before 01:00) → skip that day's H1 wave.
        # Reasons: div_exit (original), bj_carry_1h_flat (overnight wash), sl/liq.
        if (
            bj01_skip_h1_h0_long_div_v
            and bj01_rev_on
            and side_l == "long"
            and reason
            in ("div_exit", "bj_carry_1h_flat", "sl", "liq")
        ):
            try:
                hit_day = _bj_day_str(int(hit_ts))
                # 会话日标签日的 BJ 钟点 rule_h1（day_shift=12 时是该日 13:00）。
                h1_open = int(
                    datetime.strptime(
                        hit_day + f" {bj01_rule_h1:02d}:00:00",
                        "%Y-%m-%d %H:%M:%S",
                    )
                    .replace(tzinfo=bt.BJ)
                    .timestamp()
                    * 1000
                )
                if int(hit_ts) <= int(h1_open):
                    bj01_h0_long_div_days.add(hit_day)
            except Exception:
                pass
        # A hourly: long wash → cool same-side new entries next BJ hour.
        if (
            bj01_next_hour_cool_after_long_wash_v
            and bj01_rev_on
            and side_l == "long"
            and reason
            in (
                "div_exit",
                "bj_carry_1h_flat",
                "sl",
                "liq",
                "shallow_mae",
                "soft_peak_mae",
            )
        ):
            try:
                hit_dt = datetime.fromtimestamp(int(hit_ts) / 1000.0, tz=bt.BJ)
                next_ts = int(hit_ts) + int(bt.HOUR_MS)
                next_dt = datetime.fromtimestamp(next_ts / 1000.0, tz=bt.BJ)
                bj01_long_cool_hours.add(
                    f"{next_dt.strftime('%Y-%m-%d')}:{int(next_dt.strftime('%H'))}"
                )
            except Exception:
                pass
        eq += pnl
        rebalance_risk_sleeve()
        n_exit += 1
        if side_l == "long":
            pnl_long_sum += float(pnl)
            n_exit_long += 1
            if reason == "tp":
                n_tp_long += 1
            elif reason == "sl":
                n_sl_long += 1
                # ugl_dom: N long/sl on freeze day → stop freeze fills (thr_no_entry)
                if (
                    freeze_long_sl_day_cap_v > 0
                    and bool(getattr(major_up_pol, "dominate_gainer_vs_loser", False))
                    and day_up_dom_ok in (True, "long")
                    and day_up_freeze_day == day
                ):
                    if freeze_long_sl_day != day:
                        freeze_long_sl_day = day
                        freeze_long_sl_count = 0
                    freeze_long_sl_count += 1
                    if freeze_long_sl_count >= freeze_long_sl_day_cap_v:
                        day_up_dom_ok = False
                        thr_no_entry_day = day
                        n_freeze_long_sl_cool += 1
        else:
            pnl_short_sum += float(pnl)
            n_exit_short += 1
            if reason == "tp":
                n_tp_short += 1
            elif reason == "sl":
                n_sl_short += 1
        if side_l == "long":
            _exit_px = float(leg.o) * (1.0 + float(ret))
        else:
            _exit_px = float(leg.o) * (1.0 - float(ret))
        _bar_close = 0.0
        if intrabar is not None and _exit_px > 0:
            try:
                h0 = (int(hit_ts) // bt.HOUR_MS) * bt.HOUR_MS
                bar0 = (int(hit_ts) // 60_000) * 60_000
                rows_1m = intrabar._hour_rows(leg.inst, "1m", h0, fetch=False)
                for r in rows_1m or []:
                    if int(float(r[0])) == int(bar0):
                        _bar_close = float(r[4])
                        break
            except Exception:
                _bar_close = 0.0
        if _exit_px > 0:
            recent_exit_px[leg.inst] = (
                int(hit_ts),
                float(_exit_px),
                float(_bar_close or 0.0),
            )
        if reason == "liq":
            n_liq += 1
        if reason == "tp":
            n_tp += 1
            consec_sl_streak = 0
            streak = int(tp_consec_streak.get(leg.inst) or 0) + 1
            tp_consec_streak[leg.inst] = streak
            if BOARD_ROTATE_AFTER_TP or tp_mode == "hour":
                until = (int(hit_ts) // bt.HOUR_MS + 1) * bt.HOUR_MS
                prev = int(tp_block_until.get(leg.inst) or 0)
                tp_block_until[leg.inst] = max(prev, until)
            elif tp_mode == "cool" and tp_cool_ms > 0:
                until = int(hit_ts) + tp_cool_ms + 1
                prev = int(tp_block_until.get(leg.inst) or 0)
                tp_block_until[leg.inst] = max(prev, until)
            elif tp_pb_on:
                need = tp_pb
                if tp_ladder_on:
                    idx = min(max(0, streak - 1), len(tp_ladder) - 1)
                    need = float(tp_ladder[idx])
                if need > 0 and _exit_px > 0:
                    tp_pullback_px[leg.inst] = float(_exit_px)
                    tp_pullback_need[leg.inst] = float(need)
                else:
                    tp_pullback_px.pop(leg.inst, None)
                    tp_pullback_need.pop(leg.inst, None)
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
        elif reason == "trail_half":
            n_trail_half += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
            # still holding remainder — no trail cool / no TP streak wipe beyond streak reset
        elif reason == "trail":
            n_trail += 1
            consec_sl_streak = 0
            tp_consec_streak[leg.inst] = 0
            tp_pullback_px.pop(leg.inst, None)
            tp_pullback_need.pop(leg.inst, None)
            sl_hist.append(0.0)
            if trail_cool_ms > 0:
                until = int(hit_ts) + trail_cool_ms + 1
                prev = int(trail_block_until.get(leg.inst) or 0)
                trail_block_until[leg.inst] = max(prev, until)
        elif reason == "div_exit":
            n_div_exit += 1
            n_div_exit_legs += 1
            if short_skip_div_reentry_on and side_l == "short":
                div_exit_short_day.setdefault(day, set()).add(leg.inst)
            # H0→H1 skip flag set in close_leg (div/carry/sl during H0).
            consec_sl_streak = 0
            tp_consec_streak[leg.inst] = 0
            tp_pullback_px.pop(leg.inst, None)
            tp_pullback_need.pop(leg.inst, None)
            sl_hist.append(0.0)
            if div_cool_ms > 0:
                until = int(hit_ts) + div_cool_ms + 1
                prev = int(sl_cool_until.get(leg.inst) or 0)
                sl_cool_until[leg.inst] = max(prev, until)
        elif reason in ("sl", "liq"):
            n_sl += 1
            day_sl_count += 1
            if reason == "sl" and wave_probe_v:
                wave_sl_hour[side_l] = (int(hit_ts) // bt.HOUR_MS) * bt.HOUR_MS
            if reason == "sl" and sl_sibling_flat_v and open_legs:
                for inst, leg2 in list(open_legs.items()):
                    side2 = str(getattr(leg2, "side", "short") or "short").lower()
                    if side2 != side_l:
                        continue
                    real2 = str(getattr(leg2, "inst", "") or inst)
                    px = fill_px(real2, float(leg2.o), int(hit_ts))
                    if px <= 0:
                        row = (maps.get(real2) or {}).get(int(hit_ts))
                        if row:
                            px = float(row[1])
                    if px <= 0:
                        continue
                    ret2 = _leg_px_ret(leg2, px)
                    if ret2 >= 0:
                        continue
                    open_legs.pop(inst, None)
                    if close_leg(leg2, ret2, "sl_sibling", day, hit_ts=int(hit_ts)):
                        break
            tp_consec_streak[leg.inst] = 0
            tp_pullback_px.pop(leg.inst, None)
            tp_pullback_need.pop(leg.inst, None)
            if day_sl_cap > 0 and day_sl_count == day_sl_cap:
                n_day_sl_cap += 1
                if day_sl_flat_on and open_legs:
                    n_before = len(open_legs)
                    # Only flatten *losing* legs on the SL side — full same-side flat
                    # nukes Nov trail winners (r3/r4 Nov 994→572).
                    n_closed = 0
                    for inst, leg2 in list(open_legs.items()):
                        side2 = str(getattr(leg2, "side", "short") or "short").lower()
                        if side2 != side_l:
                            continue
                        real2 = str(getattr(leg2, "inst", "") or inst)
                        px = fill_px(real2, float(leg2.o), int(hit_ts))
                        if px <= 0:
                            row = (maps.get(real2) or {}).get(int(hit_ts))
                            if row:
                                px = float(row[1])
                        if px <= 0:
                            continue
                        ret2 = _leg_px_ret(leg2, px)
                        if ret2 >= 0:
                            continue
                        open_legs.pop(inst, None)
                        if close_leg(
                            leg2, ret2, "day_sl_flat", day, hit_ts=int(hit_ts)
                        ):
                            break
                        n_closed += 1
                    if n_closed > 0:
                        n_day_sl_flat += 1
                        n_day_sl_flat_legs += n_closed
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
                    # Loss-only same-side (match day_sl_flat Nov safety).
                    for inst, leg2 in list(open_legs.items()):
                        side2 = str(getattr(leg2, "side", "short") or "short").lower()
                        if side2 != side_l:
                            continue
                        real2 = _real_inst(inst, leg2)
                        px = fill_px(real2, float(leg2.o), int(hit_ts))
                        if px <= 0:
                            row = (maps.get(real2) or {}).get(int(hit_ts))
                            if row:
                                px = float(row[1])
                        if px <= 0:
                            continue
                        ret2 = _leg_px_ret(leg2, px)
                        if ret2 >= 0:
                            continue
                        open_legs.pop(inst, None)
                        if close_leg(
                            leg2, ret2, "consec_flat", day, hit_ts=int(hit_ts)
                        ):
                            break
            if sl_cool_bj_day_on or cool_ms > 0:
                # +1ms so the next cool_h hourly bars are blocked on 1H stamps
                if sl_cool_bj_day_on:
                    # Rest of BJ day: cool until next BJ midnight.
                    dt_h = datetime.fromtimestamp(int(hit_ts) / 1000.0, tz=bt.BJ)
                    day0 = dt_h.replace(hour=0, minute=0, second=0, microsecond=0)
                    until = int((day0 + timedelta(days=1)).timestamp() * 1000)
                else:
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
        elif reason == "dead_leg":
            n_dead_leg += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "peak_stall":
            n_peak_stall += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "mae_dom":
            n_mae_dom += 1
        elif reason == "shallow_mae":
            n_shallow_mae += 1
        elif reason == "soft_peak_mae":
            n_soft_peak_mae += 1
        elif reason == "ake_fast":
            n_ake_fast += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "adverse_vel":
            n_adverse_vel += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "grind_exit":
            n_grind_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "soft_grind":
            n_soft_grind += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "shallow_stuck":
            n_shallow_stuck += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "ct_shape":
            n_ct_shape += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "vh_exit":
            n_vh_exit += 1
        elif reason == "park2_exit":
            n_park2_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "park4_exit":
            n_park4_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "fade3_exit":
            n_fade3_exit += 1
        elif reason == "act10_exit":
            n_act10_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "wif_exit":
            n_wif_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "aave_exit":
            n_aave_exit += 1
        elif reason == "pnut_exit":
            n_pnut_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "fart_exit":
            n_fart_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "bera_exit":
            n_bera_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "cap_exit":
            n_cap_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "dood_exit":
            n_dood_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "plat_exit":
            n_plat_exit += 1
            consec_sl_streak = 0
            sl_hist.append(0.0)
        elif reason == "aixbt_exit":
            n_aixbt_exit += 1
            consec_sl_streak = 0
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
            # Board-wide short cool after any short SL (rotating alts bypass inst cool).
            if side_l == "short" and (
                short_sl_dump_cool_h_v > 0 or short_sl_board_cool_bj_day_on
            ):
                if short_sl_board_cool_bj_day_on:
                    d0 = datetime.fromtimestamp(int(hit_ts) / 1000.0, bt.BJ)
                    nxt = d0.replace(
                        hour=0, minute=0, second=0, microsecond=0
                    ) + timedelta(days=1)
                    until = int(nxt.timestamp() * 1000)
                else:
                    until = int(hit_ts) + int(short_sl_dump_cool_h_v * bt.HOUR_MS)
                major_flat_short_cool_until = max(
                    int(major_flat_short_cool_until), until
                )
                n_short_sl_dump_cool += 1
        if (
            side_l == "short"
            and reason == "bj_open_flat_loss"
            and bj_flat_loss_short_cool_h_v > 0
        ):
            major_flat_short_cool_until = max(
                int(major_flat_short_cool_until),
                int(hit_ts) + int(bj_flat_loss_short_cool_h_v * bt.HOUR_MS),
            )
            n_bj_flat_loss_short_cool += 1
        if reason == "tp":
            st["n_tp"] += 1
        if pnl > 0:
            st["n_win"] += 1
        if keep_trades:
            def _r4(v: float | None) -> float | None:
                if v is None:
                    return None
                return round(float(v), 6)

            trades.append(
                {
                    "inst": leg.inst,
                    "entry_ts": int(leg.entry_ts),
                    "exit_ts": int(hit_ts),
                    "entry_bj": datetime.fromtimestamp(
                        int(leg.entry_ts) / 1000.0, bt.BJ
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                    "exit_bj": datetime.fromtimestamp(
                        int(hit_ts) / 1000.0, bt.BJ
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                    "day": day,
                    "reason": reason,
                    "regime": str(getattr(leg, "regime", "") or ""),
                    "hedge_side": str(getattr(leg, "hedge_side", "") or ""),
                    "rank_ret": round(float(leg.rank_ret), 6),
                    "side": str(getattr(leg, "side", "short") or "short"),
                    "entry_px": round(float(leg.o), 8),
                    "exit_px": round(float(_exit_px), 8) if _exit_px > 0 else None,
                    "px_ret": round(float(ret), 6),
                    "pnl": round(float(pnl), 4),
                    "margin": round(float(use_m), 4),
                    "hold_h": round((int(hit_ts) - int(leg.entry_ts)) / bt.HOUR_MS, 3),
                    "eq_after": round(float(eq), 4),
                    "mtm_after": round(float(mtm_eq(int(hit_ts))), 4),
                    "btc_day_ret": _r4(getattr(leg, "btc_day_ret", None)),
                    "eth_day_ret": _r4(getattr(leg, "eth_day_ret", None)),
                    "sol_day_ret": _r4(getattr(leg, "sol_day_ret", None)),
                    "btc_day_ret_exit": _r4(
                        _major_ret_now("BTC-USDT-SWAP", int(hit_ts), None)
                    ),
                    "eth_day_ret_exit": _r4(
                        _major_ret_now("ETH-USDT-SWAP", int(hit_ts), None)
                    ),
                    "sol_day_ret_exit": _r4(
                        _major_ret_now("SOL-USDT-SWAP", int(hit_ts), None)
                    ),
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
        """Frozen open-Nh at hour open (causal at :00)."""
        hour_ts = int(hour_ts)
        if hour_ts not in board_by_hour:
            ov = (board_override or {}).get(hour_ts) if board_override else None
            if isinstance(ov, dict) and (ov.get("rets") or {}):
                board_by_hour[hour_ts] = {
                    "rets": dict(ov.get("rets") or {}),
                    "vols": dict(ov.get("vols") or {}),
                    "source": str(ov.get("source") or "board_override"),
                }
            else:
                # Must honor GATES["min_vol"] (live F_sl10 = 2e6 USDT quote).
                # Default arg on board_open_nh is still 20e6 — omitting it made
                # hourly live↔BT compare show identical raw tops (monitor builds
                # board with 2e6) while sim entries used a 20e6 universe.
                board_by_hour[hour_ts] = bt.board_open_nh(
                    maps,
                    hour_ts,
                    vol_idx=vol_idx,
                    rank_h=rank_h,
                    min_board_vol=float(bt.GATES.get("min_vol") or 10e6),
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
        min_board_vol = float(bt.GATES.get("min_vol") or 10e6)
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

    def pool_top_n(
        hour_ts: int, *, long_board: bool, entry_side: str = "short"
    ) -> tuple[list[str], dict[str, float]]:
        """TopN after deny / 新币未满龄 / |r|≥max_abs / 24h路径 顺延 — displace 对顺位币同样生效。"""
        board = board_at_hour(int(hour_ts))
        rets = dict(board.get("rets") or {})
        if len(rets) < 2:
            return [], rets
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        max_abs = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
        side = "long" if str(entry_side or "short").lower() == "long" else "short"
        top: list[str] = []
        for inst, rr in ordered:
            if inst in deny:
                continue
            if too_young(inst, int(hour_ts)):
                continue
            try:
                if abs(float(rr)) >= max_abs:
                    continue
            except Exception:
                continue
            if side == "short" and up24_thr > 0 and saw_up_move_24h(inst, int(hour_ts), up24_thr):
                continue
            if side == "long" and down24_thr > 0 and saw_down_move_24h(inst, int(hour_ts), down24_thr):
                continue
            top.append(inst)
            if len(top) >= int(bt.TOP_N):
                break
        return top, rets

    def passes_displace(
        inst: str, hour_ts: int, *, long_board: bool, entry_side: str = "short"
    ) -> bool:
        """Reject new TopN entrants that only filled vacancies left by leavers.

        Short: leavers rose (open24 up); candidate not a genuine dump vs leavers/own.
        Long: leavers fell (open24 down); candidate not a genuine pump.
        now_top = 顺延后 TopN，避免顺位币因不在原始 TopN 而免检。
        """
        if not displace_on:
            return True
        hour_ts = int(hour_ts)
        prev_ts = hour_ts - bt.HOUR_MS
        now_top, now_rets = pool_top_n(hour_ts, long_board=long_board, entry_side=entry_side)
        prev_top, prev_rets = pool_top_n(prev_ts, long_board=long_board, entry_side=entry_side)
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

    def adverse_move_6h(inst: str, hour_ts: int, *, side: str) -> float | None:
        """6H extreme → open adverse move (causal at hour open).

        long: (high_6h − open)/high  — 已从高点回撤
        short: (open − low_6h)/low   — 已从低点反弹
        """
        m = maps.get(inst) or {}
        row_now = m.get(int(hour_ts))
        if not row_now:
            return None
        try:
            o = float(row_now[1])
        except Exception:
            return None
        if o <= 0:
            return None
        hi = None
        lo = None
        for k in range(1, 7):
            row = m.get(int(hour_ts) - k * bt.HOUR_MS)
            if not row:
                continue
            try:
                h = float(row[2])
                l = float(row[3])
            except Exception:
                continue
            if h > 0:
                hi = h if hi is None else max(hi, h)
            if l > 0:
                lo = l if lo is None else min(lo, l)
        if str(side).lower() == "long":
            if hi is None or hi <= 0:
                return None
            return (hi - o) / hi
        if lo is None or lo <= 0:
            return None
        return (o - lo) / lo

    def pick_targets(
        now_ts: int,
        *,
        long_board: bool = False,
        entry_side: str = "short",
        board_rets_override: dict | None = None,
        allow_short_majors_up: bool = False,
    ) -> tuple[list[str], dict]:
        nonlocal n_skip_major, n_skip_displace, n_skip_young, n_skip_up24, n_skip_down24
        nonlocal n_skip_bounce_guard, n_skip_bj_morning, n_skip_btc_day, n_skip_dd6
        nonlocal n_skip_prior_2h, n_skip_major_flat_cool, n_skip_btc_lag
        nonlocal n_skip_btc_h1, btc_h1_block_day, n_skip_prior1h_ext
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        side = "long" if str(entry_side or "short").lower() == "long" else "short"
        if board_rets_override and isinstance(board_rets_override.get("rets"), dict):
            rets = dict(board_rets_override.get("rets") or {})
            vols = dict(board_rets_override.get("vols") or {})
        else:
            board = board_for_fill(int(now_ts))
            rets = dict(board.get("rets") or {})
            vols = board.get("vols") or {}
        if len(rets) < 8:
            return [], {}
        # Mainstream up filter only for short crush board (longs want majors up)
        # ugs 涨幅榜开空：允许在 majors_up 时开空，跳过此闸
        if (
            major_gate_on
            and side == "short"
            and (not allow_short_majors_up)
            and shorts_blocked_by_major(
                int(now_ts), _bj_day_str(int(now_ts)), rets
            )
        ):
            n_skip_major += 1
            return [], {}
        if (
            side == "short"
            and (
                major_flat_short_cool_h_v > 0
                or short_sl_dump_cool_h_v > 0
                or short_sl_board_cool_bj_day_on
                or bj_flat_loss_short_cool_h_v > 0
            )
            and int(now_ts) < int(major_flat_short_cool_until)
        ):
            n_skip_major_flat_cool += 1
            return [], {}
        if skip_btc_day_v > 0 and side == "short":
            btc_r = _btc_ret_vs_day_open(int(now_ts))
            if btc_r is not None and float(btc_r) > float(skip_btc_day_v):
                n_skip_btc_day += 1
                return [], {}
        if skip_btc_h1_thr_v > 0 and side == "short":
            day_s = _bj_day_str(int(now_ts))
            if btc_h1_block_day == day_s:
                n_skip_btc_h1 += 1
                return [], {}
            h1 = _btc_first_hour_ret(day_s, int(now_ts))
            if h1 is not None and float(h1) > float(skip_btc_h1_thr_v):
                btc_h1_block_day = day_s
                n_skip_btc_h1 += 1
                return [], {}
        if (
            bounce_guard_on
            and bounce_sticky_on
            and side == "short"
            and bounce_block_day == _bj_day_str(int(now_ts))
        ):
            n_skip_bounce_guard += 1
            return [], {}
        if block_short_before_h > 0 and side == "short":
            bj_h = int(
                datetime.fromtimestamp(int(now_ts) / 1000.0, tz=bt.BJ).strftime("%H")
            )
            if bj_h < block_short_before_h:
                n_skip_bj_morning += 1
                return [], {}
        vals = list(rets.values())
        if max(vals) - min(vals) < bt.GATES["min_disp"]:
            return [], {}
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        # Short board / 跌幅榜开多: 原始前 TopN 必须各自 ≤ -min_abs，否则整轮不开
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
            # deny / 新币未满龄 / |r|≥max_abs 不占 TopN 坑位（顺延），与现网 _pick_board 对齐
            if inst in deny:
                continue
            if too_young(inst, int(now_ts)):
                n_skip_young += 1
                continue
            ar = abs(rr)
            if ar >= max_abs_eff:
                continue
            # 空：24H 曾涨≥thr 顺延；多：24H 曾跌≥thr 顺延
            if side == "short" and up24_thr > 0 and saw_up_move_24h(inst, hour_ts, up24_thr):
                n_skip_up24 += 1
                continue
            if side == "long" and down24_thr > 0 and saw_down_move_24h(inst, hour_ts, down24_thr):
                n_skip_down24 += 1
                continue
            if prior_2h_trend_on and not prior_2h_trend_ok(inst, hour_ts, side):
                n_skip_prior_2h += 1
                continue
            if skip_prior1h_ext(inst, hour_ts, side):
                n_skip_prior1h_ext += 1
                continue
            if btc_lag_skip_thr > 0 and (
                not btc_lag_long_only_v or str(side).lower() == "long"
            ):
                lead = btc_lead_5m(inst, int(now_ts), side)
                if lead is not None and float(lead) < -btc_lag_skip_thr + 1e-15:
                    n_skip_btc_lag += 1
                    continue
            considered += 1
            if considered > bt.TOP_N:
                break
            if ar < bt.GATES["min_abs_ret"]:
                continue
            if vols.get(inst, 0) < bt.GATES["min_vol"]:
                continue
            if long_board and float(rr) <= 0:
                continue
            if (not long_board) and float(rr) >= 0:
                continue
            if not passes_displace(
                inst, hour_ts, long_board=long_board, entry_side=side
            ):
                n_skip_displace += 1
                continue
            dd6_thr = skip_dd6_long if side == "long" else skip_dd6
            if dd6_thr > 0:
                adv = adverse_move_6h(inst, hour_ts, side=side)
                if adv is not None and float(adv) >= dd6_thr - 1e-15:
                    n_skip_dd6 += 1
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

    def fill_px(inst: str, hour_open: float, now_ts: int, *, fetch: bool = True) -> float:
        """非开仓盯市/出场近似。

        细轨 majors_maps：小时内强制 1m（基线1m）或 1s（附录1s），禁止 1H。
        基线1H / legacy：小时内 1m（legacy 可回落上根 1H close）。
        """
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        at_hour_end = int(now_ts) >= int(hour_ts) + bt.HOUR_MS - 1
        if at_hour_end:
            row = (maps.get(inst) or {}).get(hour_ts)
            if row:
                try:
                    c = float(row[4])
                    if c > 0:
                        return c
                except Exception:
                    pass
        if int(now_ts) <= int(hour_ts) + 1:
            return float(hour_open) if float(hour_open or 0) > 0 else 0.0
        # 细轨盯市
        if majors_maps_v is not None:
            if intrabar is None:
                raise RuntimeError(
                    f"fill_px fine mid-hour needs IntraBar {inst} @{now_ts}"
                )
            if fine_use_1m:
                px = float(
                    intrabar.last_px(
                        inst,
                        int(now_ts),
                        maps,
                        fetch=bool(fetch),
                        prefer=("1m",),
                        allow_maps_fallback=False,
                    )
                    or 0.0
                )
                if px <= 0 and fetch:
                    raise RuntimeError(f"fill_px missing 1m last {inst} @{now_ts}")
                return px
            if not fetch and not legacy_px_on:
                px = float(intrabar.last_px_1s(inst, int(now_ts), fetch=False) or 0.0)
                return px if px > 0 else 0.0
            px = float(intrabar.last_px_1s(inst, int(now_ts), fetch=True) or 0.0)
            if px > 0:
                return px
            px = float(intrabar.last_px_1s(inst, int(now_ts), fetch=True) or 0.0)
            if px <= 0:
                raise RuntimeError(f"fill_px missing 1s last {inst} @{now_ts}")
            return px
        if intrabar is None:
            if legacy_px_on:
                prev = (maps.get(inst) or {}).get(int(hour_ts) - bt.HOUR_MS)
                if prev:
                    try:
                        c = float(prev[4])
                        if c > 0:
                            return c
                    except Exception:
                        pass
                return float(hour_open) if float(hour_open or 0) > 0 else 0.0
            raise RuntimeError(
                f"fill_px mid-hour needs IntraBar (no 1H fallback) {inst} @{now_ts}"
            )
        want_fetch = bool(fetch)
        last = intrabar.last_px(
            inst,
            now_ts,
            maps,
            fetch=want_fetch,
            prefer=("1m",),
            allow_maps_fallback=bool(legacy_px_on),
        )
        if last and float(last) > 0:
            return float(last)
        if want_fetch or legacy_px_on:
            for ht in (hour_ts, hour_ts - bt.HOUR_MS):
                try:
                    intrabar._hour_rows(inst, "1m", int(ht), fetch=True)
                except Exception:
                    pass
            last = intrabar.last_px(
                inst,
                now_ts,
                maps,
                fetch=True,
                prefer=("1m",),
                allow_maps_fallback=bool(legacy_px_on),
            )
            if last and float(last) > 0:
                return float(last)
        if legacy_px_on:
            prev = (maps.get(inst) or {}).get(int(hour_ts) - bt.HOUR_MS)
            if prev:
                try:
                    c = float(prev[4])
                    if c > 0:
                        return c
                except Exception:
                    pass
            return float(hour_open) if float(hour_open or 0) > 0 else 0.0
        return 0.0

    def _entry_last_1s(inst: str, now_ts: int, hour_open: float = 0.0) -> float:
        """开仓那一刻的已收盘价。先 1s，没有再 5s、15s、30s，再不行用已收盘 1m。

        以当时已收盘 1 分钟价为账。秒级收盘和它对得上（差 5% 以内）才用，
        从细到粗取第一档对上的。秒级都缺或都对不上 → 用 1m 收盘，不跳过、不 raise。
        交易所没有 10s。退市币（如 ICX）常无秒 K，落到 1m。
        2026-05-01 前不拉/不用 1s（当时没有真 1s，禁止拿假线补 2025）。
        """
        if intrabar is None:
            raise RuntimeError(f"entry_px needs IntraBar for {inst} @ {now_ts}")
        from bt_intrabar import allow_1s_hist

        t_ms = int(now_ts)
        ref = float(
            intrabar.last_px(
                inst,
                t_ms,
                maps,
                fetch=True,
                prefer=("1m",),
                allow_maps_fallback=False,
            )
            or 0.0
        )
        if ref <= 0 and float(hour_open or 0) > 0:
            ref = float(hour_open)
        logged = getattr(_entry_last_1s, "_drop_logged", None)
        if logged is None:
            logged = set()
            _entry_last_1s._drop_logged = logged
        for bar, ms in (("1s", 1_000), ("5s", 5_000), ("15s", 15_000), ("30s", 30_000)):
            if bar == "1s" and not allow_1s_hist(t_ms):
                continue
            for lookback in (180_000, 600_000):
                rows = intrabar._window_rows(
                    inst, bar, t_ms - lookback, t_ms, fetch=True
                ) or []
                prev = None
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                    except Exception:
                        continue
                    if rt + ms <= t_ms:
                        prev = r
                    elif rt >= t_ms:
                        break
                if prev is None:
                    continue
                try:
                    c = float(prev[4])
                except Exception:
                    c = 0.0
                if c <= 0:
                    continue
                agrees = ref > 0 and abs(c / ref - 1.0) <= 0.05
                if not agrees:
                    key = (inst, bar)
                    if ref > 0 and key not in logged:
                        logged.add(key)
                        print(
                            f"  [entry] drop {bar} {inst} px={c} ref1m={ref} @{t_ms}",
                            flush=True,
                        )
                    break
                return c
        # 秒级缺或都不靠谱 → 已收盘 1m（退市无秒 K 也成交，不跳过）
        if ref > 0:
            key = (inst, "1m_fallback")
            if key not in logged:
                logged.add(key)
                print(
                    f"  [entry] fallback 1m {inst} px={ref} @{t_ms}",
                    flush=True,
                )
            return ref
        raise RuntimeError(f"entry_px missing 1s..30s and 1m last {inst} @{t_ms}")

    def entry_px(inst: str, hour_open: float, now_ts: int) -> float:
        """开仓成交价：整点用 hour_open；小时内 1s→5s→15s→30s→1m，缺细不跳过。"""
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        if int(now_ts) <= int(hour_ts) + 1:
            return float(hour_open) if float(hour_open or 0) > 0 else 0.0
        if intrabar is None:
            raise RuntimeError(
                f"entry_px mid-hour needs IntraBar {inst} @{now_ts}"
            )
        if majors_maps_v is not None:
            return _entry_last_1s(inst, int(now_ts), float(hour_open or 0))
        px = float(
            intrabar.last_px(
                inst,
                int(now_ts),
                maps,
                fetch=True,
                prefer=("1m",),
                allow_maps_fallback=False,
            )
            or 0.0
        )
        return px if px > 0 else 0.0

    def _btc_px_now(now_ts: int) -> float:
        """Causal BTC last/open at now_ts."""
        return float(_major_px_now("BTC-USDT-SWAP", int(now_ts)) or 0.0)

    def _eth_px_now(now_ts: int) -> float:
        return float(_major_px_now("ETH-USDT-SWAP", int(now_ts)) or 0.0)

    def _sol_px_now(now_ts: int) -> float:
        return float(_major_px_now("SOL-USDT-SWAP", int(now_ts)) or 0.0)

    def _majors_px_at(inst: str, entry_ts: int) -> float:
        px = float(_major_px_now(inst, int(entry_ts)) or 0.0)
        if px > 0:
            return px
        # 基线1s：禁止用 1H open 顶；缺则已在 _fine_px_now 强拉 1s
        if majors_maps_v is not None:
            return 0.0
        hour_ts = (int(entry_ts) // bt.HOUR_MS) * bt.HOUR_MS
        row = (maps.get(inst) or {}).get(hour_ts)
        if row:
            try:
                o = float(row[1])
                if o > 0:
                    return o
            except Exception:
                pass
        return 0.0

    def _inst_ret_lookback(inst: str, now_ts: int, win_h: float) -> float | None:
        """Causal raw ret over last win_h hours.

        Anchor: always 1H open at floor(t−win) — matches live.
        Now px:
          - 基线1H (`majors_maps=None`): 1H maps only
          - 细轨主流/脱钩: 已收盘 1m，同一分钟复用（`_px_1m_mark`）
        """
        wh = float(win_h or 0.0)
        if wh <= 0:
            return None
        ts = int(now_ts)
        t_then = ts - int(round(wh * float(bt.HOUR_MS)))
        hour_then = (t_then // bt.HOUR_MS) * bt.HOUR_MS
        row = (maps.get(inst) or {}).get(int(hour_then))
        if not row:
            return None
        try:
            px0 = float(row[1])
        except Exception:
            return None
        if px0 <= 0:
            return None
        if majors_maps_v is not None:
            px1 = _px_1m_mark(inst, ts)
        else:
            px1 = _major_px_now(inst, ts)
        if not px1 or float(px1) <= 0:
            return None
        return float(px1) / float(px0) - 1.0

    def _majors_ret_lookback(now_ts: int, win_h: float) -> float | None:
        """Mainstream raw ret over short window (mean of available BTC/ETH/SOL)."""
        b = _inst_ret_lookback("BTC-USDT-SWAP", int(now_ts), win_h)
        e = _inst_ret_lookback("ETH-USDT-SWAP", int(now_ts), win_h)
        s = _inst_ret_lookback("SOL-USDT-SWAP", int(now_ts), win_h)
        xs = [float(x) for x in (b, e, s) if x is not None]
        if not xs:
            return None
        return sum(xs) / len(xs)

    def _majors_ret_since_entry(leg: Leg6, now_ts: int) -> float | None:
        """Mainstream raw ret since leg entry (mean of available BTC/ETH/SOL)."""
        btc_e = float(getattr(leg, "btc_entry", 0.0) or 0.0)
        if btc_e <= 0:
            btc_e = _majors_px_at("BTC-USDT-SWAP", int(leg.entry_ts))
            if btc_e > 0:
                leg.btc_entry = float(btc_e)
        btc_now = _btc_px_now(int(now_ts))
        btc_raw = (btc_now - btc_e) / btc_e if btc_e > 0 and btc_now > 0 else None
        eth_e = float(getattr(leg, "eth_entry", 0.0) or 0.0)
        if eth_e <= 0:
            eth_e = _majors_px_at("ETH-USDT-SWAP", int(leg.entry_ts))
            if eth_e > 0:
                leg.eth_entry = float(eth_e)
        eth_now = _eth_px_now(int(now_ts))
        eth_raw = (eth_now - eth_e) / eth_e if eth_e > 0 and eth_now > 0 else None
        sol_e = float(getattr(leg, "sol_entry", 0.0) or 0.0)
        if sol_e <= 0:
            sol_e = _majors_px_at("SOL-USDT-SWAP", int(leg.entry_ts))
            if sol_e > 0:
                leg.sol_entry = float(sol_e)
        sol_now = _sol_px_now(int(now_ts))
        sol_raw = (sol_now - sol_e) / sol_e if sol_e > 0 and sol_now > 0 else None
        xs = [float(x) for x in (btc_raw, eth_raw, sol_raw) if x is not None]
        if not xs:
            return None
        return sum(xs) / len(xs)

    def _day_is_loose(now_ts: int) -> bool:
        """顺放逆收：acct=账户日盈亏；majors_align=主流日开确认当前侧向才豪放。"""
        nonlocal day_regime_tight
        if not day_pnl_regime_on:
            return False
        if day_regime_anchor_v == "majors_align":
            side = str(last_hedge_flow_side or "").lower()
            thr = float(day_regime_red_thr_v)
            if thr <= 0:
                thr = float(day_flow_thr) if day_flow_thr > 0 else 0.005
            recover = float(day_regime_recover_thr_v)
            if recover <= 0:
                recover = max(0.5 * thr, 0.002)
            if side == "long":
                conf_hi = _majors_thr_long(thr, int(now_ts))
                conf_lo = _majors_thr_long(recover, int(now_ts))
            elif side == "short":
                conf_hi = _majors_thr_short(thr, int(now_ts))
                conf_lo = _majors_thr_short(recover, int(now_ts))
            else:
                # 尚无侧向 → 收紧（少在混沌里放宽 trail）
                day_regime_tight = True
                return False
            if day_regime_tight:
                if conf_lo:
                    day_regime_tight = False
            else:
                if not conf_hi:
                    day_regime_tight = True
            return not day_regime_tight
        # acct (legacy)
        snap = float(snap_mtm)
        if snap <= 0:
            return True
        try:
            m = float(mtm_eq(int(now_ts), clamp_band=False))
        except Exception:
            m = float(eq)
        ret = m / snap - 1.0
        red_thr = float(day_regime_red_thr_v)
        if red_thr <= 0:
            return m >= snap - 1e-9
        recover = float(day_regime_recover_thr_v)
        if recover <= 0:
            recover = 0.5 * red_thr
        if day_regime_tight:
            if ret >= -recover - 1e-15:
                day_regime_tight = False
        else:
            if ret <= -red_thr + 1e-15:
                day_regime_tight = True
        return not day_regime_tight

    def _day_is_green(now_ts: int) -> bool:
        # backward-compatible name → loose
        return _day_is_loose(int(now_ts))

    def _trail_is_wide(now_ts: int) -> bool:
        """追踪豪放。倍数=1 时跟开仓同一套；>1 时只看主流日开深度，不改开仓。"""
        nonlocal day_trail_wide
        if trail_wide_if_acct_green_v:
            snap = float(snap_mtm)
            if snap <= 0:
                day_trail_wide = True
                return True
            try:
                m = float(mtm_eq(int(now_ts), clamp_band=False))
            except Exception:
                m = float(eq)
            ret = m / snap - 1.0
            if day_trail_wide:
                if ret <= -0.01:
                    day_trail_wide = False
            elif ret >= -0.005:
                day_trail_wide = True
            return day_trail_wide
        if day_loose_thr_mult_v <= 1.0:
            return _day_is_loose(int(now_ts))
        side = str(last_hedge_flow_side or "").lower()
        thr = float(day_regime_red_thr_v)
        if thr <= 0:
            thr = float(day_flow_thr) if day_flow_thr > 0 else 0.005
        hi = thr * day_loose_thr_mult_v
        if side == "long":
            at_hi = _majors_thr_long(hi, int(now_ts))
            at_lo = _majors_thr_long(thr, int(now_ts))
        elif side == "short":
            at_hi = _majors_thr_short(hi, int(now_ts))
            at_lo = _majors_thr_short(thr, int(now_ts))
        else:
            day_trail_wide = False
            return False
        if day_trail_wide:
            if not at_lo:
                day_trail_wide = False
        elif at_hi:
            day_trail_wide = True
        return day_trail_wide

    def _eff_trail(now_ts: int) -> tuple[float, float, float]:
        """arm, gap, eff_gap — wide trail only on the trail-wide day."""
        if day_pnl_regime_on and _trail_is_wide(int(now_ts)):
            arm = day_green_trail_arm_v if day_green_trail_arm_v > 0 else trail_arm_v
            gap = day_green_trail_gap_v if day_green_trail_gap_v > 0 else trail_gap_v
        else:
            arm, gap = trail_arm_v, trail_gap_v
        return float(arm), float(gap), float(max(gap, trail_min_dist_v))

    def _track_mark_px(inst: str, now_ts: int, hour_open: float = 0.0) -> float:
        """脱钩判定用现价：细轨每分钟已收盘 1m 一次；基线1H 只用 1H。"""
        if majors_maps_v is not None:
            return float(_px_1m_mark(inst, int(now_ts)) or 0.0)
        return float(_major_px_now(inst, int(now_ts)) or 0.0)

    _div_exit_minute = [-1]

    def process_div_exit(now_ts: int, day: str) -> int:
        """Flat legs that diverge from majors on short-window (or since-entry legacy)."""
        nonlocal n_skip_div_exit_profit
        if not open_legs:
            return 0
        if div_exit_thr_v <= 0 and div_exit_adverse_thr_v <= 0:
            return 0
        # 豪放态：基线整段关掉 divx。反向脱钩变体不在这里返回，同向腿在下面跳过。
        loose_day = (
            day_pnl_regime_on
            and _day_is_loose(int(now_ts))
            and not div_keep_when_loose_v
        )
        if loose_day and not div_exit_against_v and div_exit_adverse_thr_v <= 0:
            return 0
        # 脱钩每分钟判一次。30s 轮询落在同一分钟时价格仍是同一根已收盘 1m。
        minute = int(now_ts) // 60_000
        if minute == _div_exit_minute[0]:
            return 0
        _div_exit_minute[0] = minute
        n_closed = 0
        use_win = div_lookback_h_v > 0
        for inst, leg in list(open_legs.items()):
            if int(now_ts) - int(leg.entry_ts) < int(div_exit_min_hold_ms):
                continue
            real = _real_inst(inst, leg)
            side = str(getattr(leg, "side", "short") or "short").lower()
            if use_win:
                maj_raw = _majors_ret_lookback(int(now_ts), div_lookback_h_v)
                coin_raw = _inst_ret_lookback(real, int(now_ts), div_lookback_h_v)
                if maj_raw is None or coin_raw is None:
                    continue
            else:
                maj_raw = _majors_ret_since_entry(leg, int(now_ts))
                if maj_raw is None:
                    continue
                coin_raw = None
            # 判定+divx平仓价跟轨：1H 轨绝不 fill_px→1m
            px = _track_mark_px(real, int(now_ts))
            if px <= 0:
                continue
            lookback_coin = coin_raw
            if coin_raw is None:
                coin_raw = (px - float(leg.o)) / float(leg.o) if float(leg.o) > 0 else 0.0
            side_sign = 1.0 if side == "long" else -1.0
            # keep_profit always vs own entry (not short-window)
            leg_ret = side_sign * (
                (px - float(leg.o)) / float(leg.o) if float(leg.o) > 0 else 0.0
            )
            if div_exit_keep_profit_on and leg_ret >= 0.0:
                n_skip_div_exit_profit += 1
                continue
            if div_exit_adverse_thr_v > 0 and lookback_coin is not None:
                # 主流和这只币都往仓位反方向走出门槛才平。同向滞后不走这里。
                adv = float(div_exit_adverse_thr_v)
                against = False
                if loose_day:
                    confirmed = str(last_hedge_flow_side or "").lower()
                    against = confirmed in ("long", "short") and side != confirmed
                elif side == "long":
                    against = float(maj_raw) <= -adv
                else:
                    against = float(maj_raw) >= adv
                coin_against = (
                    float(lookback_coin) <= -adv
                    if side == "long"
                    else float(lookback_coin) >= adv
                )
                if against and coin_against:
                    open_legs.pop(inst, None)
                    if close_leg(
                        leg, _leg_px_ret(leg, px), "div_exit", day, hit_ts=int(now_ts)
                    ):
                        break
                    n_closed += 1
                    continue
            if div_exit_thr_v <= 0:
                continue
            # 综合：绿日关掉同向滞后；反向同错已在上面处理。against 变体仍走下面。
            if loose_day and not div_exit_against_v:
                continue
            if div_exit_against_v:
                # 同向不算脱钩。绿日用当天已确认的侧向；否则用这 2 小时主流是否反向走过门槛。
                if loose_day:
                    confirmed = str(last_hedge_flow_side or "").lower()
                    if confirmed not in ("long", "short") or side == confirmed:
                        continue
                elif div_exit_min_btc_v > 0:
                    if side == "long" and float(maj_raw) > -div_exit_min_btc_v:
                        continue
                    if side != "long" and float(maj_raw) < div_exit_min_btc_v:
                        continue
            elif div_exit_min_btc_v > 0:
                if side == "long" and float(maj_raw) < div_exit_min_btc_v:
                    continue
                if side != "long" and float(maj_raw) > -div_exit_min_btc_v:
                    continue
            edge = side_sign * (float(coin_raw) - float(maj_raw))
            if edge >= -div_exit_thr_v:
                continue
            open_legs.pop(inst, None)
            if close_leg(leg, _leg_px_ret(leg, px), "div_exit", day, hit_ts=int(now_ts)):
                break
            n_closed += 1
        return n_closed

    def mtm_eq(now_ts: int, *, clamp_band: bool = True) -> float:
        """Realized cash + unrealized PnL (short or long legs).

        When clamp_band=True (default): clamp per-leg mark to [−sl, +tp] for melt/DD
        (live would already have exited outside that band). For live↔BT equity
        compare at hour end, call with clamp_band=False so MTM matches totalEq.
        """
        u = 0.0
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        tp_cap = float(tp) if float(tp or 0) > 0 else 0.0
        sl_cap = float(sl) if float(sl or 0) > 0 else 0.0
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
            if clamp_band:
                if tp_cap > 0:
                    ret = min(ret, tp_cap)
                if sl_cap > 0:
                    ret = max(ret, -sl_cap)
            u += leg.margin * _leg_lever(leg) * ret
        return eq + u

    def low24_px(inst: str, hour_ts: int) -> float | None:
        """Rolling 24h low from *completed* 1H bars only (no current-bar lookahead)."""
        m = maps.get(inst) or {}
        lo: float | None = None
        start = int(hour_ts) - 24 * bt.HOUR_MS
        t = start
        while t < int(hour_ts):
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

    def prior_2h_trend_ok(inst: str, hour_ts: int, side: str) -> bool:
        """Causal: last 2 completed 1H closes descending (short) / ascending (long)."""
        m = maps.get(inst) or {}
        closes: list[float] = []
        for k in (1, 2, 3):
            row = m.get(int(hour_ts) - k * bt.HOUR_MS)
            if not row:
                return False
            try:
                c = float(row[4])
            except Exception:
                return False
            if c <= 0:
                return False
            closes.append(c)
        # closes[0]=h-1, [1]=h-2, [2]=h-3
        if str(side).lower() == "long":
            return closes[0] > closes[1] > closes[2]
        return closes[0] < closes[1] < closes[2]

    def prior_1h_vs_side(inst: str, hour_ts: int, side: str) -> str | None:
        """Prior completed 1H open→close vs entry side: with|against|None."""
        row = (maps.get(inst) or {}).get(int(hour_ts) - bt.HOUR_MS)
        if not row:
            return None
        try:
            o = float(row[1])
            c = float(row[4])
        except Exception:
            return None
        if o <= 0 or c <= 0:
            return None
        ch = c / o - 1.0
        if abs(ch) < 1e-12:
            return None
        want_up = str(side).lower() == "long"
        if want_up:
            return "with" if ch > 0 else "against"
        return "with" if ch < 0 else "against"

    def skip_prior1h_ext(inst: str, hour_ts: int, side: str) -> bool:
        """True = last 1H already extended with the trade side (chase)."""
        if prior1h_ext_v <= 0:
            return False
        if prior1h_ext_short_only_v and str(side).lower() != "short":
            return False
        row = (maps.get(inst) or {}).get(int(hour_ts) - bt.HOUR_MS)
        if not row:
            return False
        try:
            o = float(row[1])
            c = float(row[4])
        except Exception:
            return False
        if o <= 0 or c <= 0:
            return False
        ch = c / o - 1.0
        if str(side).lower() == "long":
            return ch > prior1h_ext_v + 1e-15
        return ch < -prior1h_ext_v - 1e-15

    _long_short_h_top_cache: dict[tuple[int, int, int], set[str]] = {}

    def long_short_h_top(hour_ts: int, rh: int, top_n: int) -> set[str]:
        """Top-N gainers on open/open-rh board at hour (for long short-horizon gate)."""
        key = (int(hour_ts), int(rh), int(top_n))
        hit = _long_short_h_top_cache.get(key)
        if hit is not None:
            return hit
        b = bt.board_open_nh(
            maps,
            int(hour_ts),
            min_board_vol=float(bt.GATES.get("min_vol") or 10e6),
            liquid_n=250,
            vol_idx=None,
            rank_h=max(1, int(rh)),
        )
        rets = b.get("rets") or {}
        vols = b.get("vols") or {}
        min_vol = float(bt.GATES.get("min_vol") or 10e6)
        out: list[str] = []
        for inst, rr in sorted(rets.items(), key=lambda x: x[1], reverse=True):
            if float(rr) <= 0:
                continue
            if float(vols.get(inst) or 0) < min_vol:
                continue
            out.append(str(inst))
            if len(out) >= max(1, int(top_n)):
                break
        s = set(out)
        _long_short_h_top_cache[key] = s
        return s

    def btc_lead_nm(inst: str, now_ts: int, side: str, mins: int) -> float | None:
        """Relative Nm lead vs BTC at entry. >0 = with trade side vs BTC. None=unknown."""
        win = max(1, int(mins)) * 60_000
        try:
            px_now = float(_px_1m_mark(inst, int(now_ts)) or 0.0)
            px_w = float(_px_1m_mark(inst, int(now_ts) - win) or 0.0)
            b_now = float(_px_1m_mark("BTC-USDT-SWAP", int(now_ts)) or 0.0)
            b_w = float(_px_1m_mark("BTC-USDT-SWAP", int(now_ts) - win) or 0.0)
        except Exception:
            return None
        if px_now <= 0 or px_w <= 0 or b_now <= 0 or b_w <= 0:
            return None
        ret = px_now / px_w - 1.0
        btc = b_now / b_w - 1.0
        if str(side).lower() == "long":
            return ret - btc
        return btc - ret

    def btc_lead_5m(inst: str, now_ts: int, side: str) -> float | None:
        return btc_lead_nm(inst, now_ts, side, btc_lag_lookback_m)

    def saw_up_move_24h(inst: str, hour_ts: int, thr: float) -> bool:
        """True if last 24 *completed* 1H bars contain a ≥thr upward move (no current-bar lookahead)."""
        if thr <= 0:
            return False
        m = maps.get(inst) or {}
        start = int(hour_ts) - 24 * bt.HOUR_MS
        min_low: float | None = None
        t = start
        while t < int(hour_ts):
            row = m.get(t)
            if row:
                try:
                    hi = float(row[2])
                    lo = float(row[3])
                except Exception:
                    hi, lo = 0.0, 0.0
                if min_low is not None and min_low > 0 and hi > 0:
                    if (hi - min_low) / min_low >= thr - 1e-15:
                        return True
                if lo > 0 and hi > 0 and (hi - lo) / lo >= thr - 1e-15:
                    return True
                if lo > 0:
                    min_low = lo if min_low is None else min(min_low, lo)
            t += bt.HOUR_MS
        return False

    def saw_down_move_24h(inst: str, hour_ts: int, thr: float) -> bool:
        """True if last 24 *completed* 1H bars contain a ≥thr downward move."""
        if thr <= 0:
            return False
        m = maps.get(inst) or {}
        start = int(hour_ts) - 24 * bt.HOUR_MS
        max_hi: float | None = None
        t = start
        while t < int(hour_ts):
            row = m.get(t)
            if row:
                try:
                    hi = float(row[2])
                    lo = float(row[3])
                except Exception:
                    hi, lo = 0.0, 0.0
                if max_hi is not None and max_hi > 0 and lo > 0:
                    if (max_hi - lo) / max_hi >= thr - 1e-15:
                        return True
                if lo > 0 and hi > 0 and (hi - lo) / hi >= thr - 1e-15:
                    return True
                if hi > 0:
                    max_hi = hi if max_hi is None else max(max_hi, hi)
            t += bt.HOUR_MS
        return False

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

    def eth_prior_day_ret(asof_day: str) -> float | None:
        xs = [c for d, c in trend_closes_eth if d < asof_day]
        if len(xs) < 2:
            return None
        a, b = float(xs[-2]), float(xs[-1])
        if a <= 0 or b <= 0:
            return None
        return b / a - 1.0

    def prior_hour_btc_ret(now_ts: int) -> float | None:
        """Prior completed 1H BTC close/open − 1 (causal at hour open)."""
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        prev = hour_ts - bt.HOUR_MS
        row = (maps.get("BTC-USDT-SWAP") or {}).get(prev)
        if not row:
            return None
        try:
            o = float(row[1])
            c = float(row[4])
        except Exception:
            return None
        if o <= 0 or c <= 0:
            return None
        return c / o - 1.0

    def prior_hour_btc_or_eth_down(now_ts: int) -> bool:
        """True if prior completed 1H candle for BTC or ETH closed below open."""
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        prev = hour_ts - bt.HOUR_MS

        def _red(inst: str) -> bool | None:
            row = (maps.get(inst) or {}).get(prev)
            if not row:
                return None
            try:
                o = float(row[1])
                c = float(row[4])
            except Exception:
                return None
            if o <= 0 or c <= 0:
                return None
            return c < o

        b = _red("BTC-USDT-SWAP")
        e = _red("ETH-USDT-SWAP")
        return bool(b is True or e is True)

    def btc_ma5_slope_4h(now_ts: int) -> float | None:
        """Relative slope of BTC 4H MA(5) using only completed 4H bars.

        Build 4H closes from 1H (UTC-aligned 4H opens). At any hour open,
        last completed 4H open = floor4(now) - 4H. Need 6 closes for two MA5s:
          ma_prev = mean(closes[-6:-1]); ma_now = mean(closes[-5:]);
          slope = ma_now/ma_prev - 1
        """
        four = 4 * bt.HOUR_MS
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        floor4 = (hour_ts // four) * four
        last_open = floor4 - four
        if last_open <= 0:
            return None
        m = maps.get("BTC-USDT-SWAP") or {}

        def _4h_close(open_ts: int) -> float | None:
            for k in range(3, -1, -1):
                row = m.get(int(open_ts) + k * bt.HOUR_MS)
                if not row:
                    continue
                try:
                    c = float(row[4])
                except Exception:
                    continue
                if c > 0:
                    return c
            return None

        closes: list[float] = []
        for i in range(5, -1, -1):
            c = _4h_close(last_open - i * four)
            if c is None:
                return None
            closes.append(float(c))
        ma_prev = sum(closes[0:5]) / 5.0
        ma_now = sum(closes[1:6]) / 5.0
        if ma_prev <= 0:
            return None
        return ma_now / ma_prev - 1.0

    def prior_hour_btc_or_eth_up(now_ts: int) -> bool:
        """True if prior completed 1H candle for BTC or ETH closed above open."""
        hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
        prev = hour_ts - bt.HOUR_MS

        def _green(inst: str) -> bool | None:
            row = (maps.get(inst) or {}).get(prev)
            if not row:
                return None
            try:
                o = float(row[1])
                c = float(row[4])
            except Exception:
                return None
            if o <= 0 or c <= 0:
                return None
            return c > o

        b = _green("BTC-USDT-SWAP")
        e = _green("ETH-USDT-SWAP")
        return bool(b is True or e is True)

    def day_flow_jobs(day: str, now_ts: int | None = None) -> list[tuple[str, int]] | None:
        """Override entry jobs from prior-day majors. None = not using day_flow."""
        nonlocal n_skip_day_flow, hour_side_regime, ma5_regime, hedge_split_locked_side, n_hedge_split_lock, hedge_split_pending_flat
        if not day_flow_on:
            return None
        thr = float(day_flow_thr)
        btc_r = btc_prior_day_ret(day)
        if day_flow == "flip_long_up":
            if btc_r is not None and float(btc_r) > thr:
                return [("long", int(max_slots))]
            return [("short", int(max_slots))]
        if day_flow in {"hedge_day_open", "hedge_day_open_prior"}:
            # Causal: BJ day-open → now. Long if >+thr_long; short if <-thr_short;
            # in-band: sticky (hedge_day_open) or prior-day flip (…_prior).
            # thr_short may differ from thr (asymmetric insurance / green months).
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            day_s = _bj_day_str(ts)
            cur = _majors_day_ret(ts, day_s)
            thr_l = float(thr)
            thr_s = float(day_flow_thr_short)
            # 基线多阈值已由 thr_no_entry 提前停开，下面这句 long 走不到，也不会写成持仓侧向。
            if cur is not None and _majors_thr_long(thr_l, ts, day_s):
                hour_side_regime = "long"
            elif cur is not None and _majors_thr_short(thr_s, ts, day_s):
                hour_side_regime = "short"
            elif day_flow == "hedge_day_open_prior":
                if btc_r is not None and float(btc_r) > thr_l:
                    hour_side_regime = "long"
                else:
                    hour_side_regime = "short"
            # else hedge_day_open: keep hour_side_regime (intraday sticky only)
            if (
                skip_short_while_majors_green_on
                and hour_side_regime == "short"
                and cur is not None
                and float(cur) > 0.0
                and not _majors_thr_short(thr_s, ts, day_s)
            ):
                n_skip_day_flow += 1
                return []
            return [(hour_side_regime, int(max_slots))]
        if day_flow == "hedge_band_day_open" or day_flow.startswith("hedge_band_day_open_"):
            # State advanced by maybe_hedge_band_step; here only map to entry jobs.
            st = str(hedge_band_state or "S0")
            if st == "S2":
                return [("long", int(max_slots))]
            if st == "S1":
                # Soft thr: watch only when hard_only (no new longs until S2).
                if band_long_hard_only_on:
                    return []
                return [("long", int(max_slots))]
            if st == "SS":
                if not band_ss_short_on:
                    return []
                return [("short", int(max_slots))]
            # S0: wait modes → no entries; default band → short
            if band_wait_mode:
                return []
            return [("short", int(max_slots))]
        if day_flow in {"hedge_split_day_open", "hedge_split_day_open_flat"}:
            # Dual half/half until first |day-open ret| > thr, then sticky single side.
            # _flat variant: on lock, flatten opposite once (caller honors pending_flat).
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            half = max(1, int(max_slots) // 2)
            if hedge_split_locked_side in ("long", "short"):
                return [(str(hedge_split_locked_side), int(max_slots))]
            day_s = _bj_day_str(ts)
            cur = _majors_day_ret(ts, day_s)
            flat_on_lock = day_flow == "hedge_split_day_open_flat"
            if cur is not None and _majors_thr_long(thr, ts, day_s):
                hedge_split_locked_side = "long"
                n_hedge_split_lock += 1
                hedge_split_pending_flat = bool(flat_on_lock)
                return [("long", int(max_slots))]
            if cur is not None and _majors_thr_short(thr, ts, day_s):
                hedge_split_locked_side = "short"
                n_hedge_split_lock += 1
                hedge_split_pending_flat = bool(flat_on_lock)
                return [("short", int(max_slots))]
            return [("short", half), ("long", half)]
        if day_flow == "flip_sticky_band":
            # BTC > +thr → long; BTC < −thr → short; else keep last side.
            if btc_r is not None and float(btc_r) > thr:
                hour_side_regime = "long"
            elif btc_r is not None and float(btc_r) < -thr + 1e-15:
                hour_side_regime = "short"
            return [(hour_side_regime, int(max_slots))]
        if day_flow == "flip_day_and_hour":
            # Long only if prior day BTC > thr AND prior hour BTC green; else short.
            ts = int(now_ts) if now_ts is not None else 0
            hr = prior_hour_btc_ret(ts) if ts > 0 else None
            if (
                btc_r is not None
                and float(btc_r) > thr
                and hr is not None
                and float(hr) > 0
            ):
                return [("long", int(max_slots))]
            return [("short", int(max_slots))]
        if day_flow == "flip_both_majors":
            # Long only when prior BTC & ETH both > thr; else short.
            eth_r = eth_prior_day_ret(day)
            if (
                btc_r is not None
                and eth_r is not None
                and float(btc_r) > thr
                and float(eth_r) > thr
            ):
                return [("long", int(max_slots))]
            return [("short", int(max_slots))]
        if day_flow == "day_or_board":
            # Day flip_long_up preference, but yield to board when preferred side
            # has 0 openable and other has names, or board majority disagrees by ≥2.
            prefer = (
                "long"
                if btc_r is not None and float(btc_r) > thr
                else "short"
            )
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                return [(prefer, int(max_slots))]
            tl_l, _ = pick_targets(ts, long_board=True, entry_side="long")
            tl_s, _ = pick_targets(ts, long_board=False, entry_side="short")
            n_l, n_s = len(tl_l), len(tl_s)
            if prefer == "long" and n_l == 0 and n_s > 0:
                return [("short", int(max_slots))]
            if prefer == "short" and n_s == 0 and n_l > 0:
                return [("long", int(max_slots))]
            if prefer == "long" and n_s >= n_l + 2:
                return [("short", int(max_slots))]
            if prefer == "short" and n_l >= n_s + 2:
                return [("long", int(max_slots))]
            return [(prefer, int(max_slots))]
        if day_flow == "long_losers_up":
            # 涨幅日：跌幅冻榜开多；非涨幅日：跌幅榜继续做空
            if btc_r is not None and float(btc_r) > thr:
                return [("long", int(max_slots))]
            return [("short", int(max_slots))]
        if day_flow == "long_losers_both_up":
            eth_r = eth_prior_day_ret(day)
            if (
                btc_r is not None
                and eth_r is not None
                and float(btc_r) > thr
                and float(eth_r) > thr
            ):
                return [("long", int(max_slots))]
            return [("short", int(max_slots))]
        if day_flow == "block_short_up":
            if btc_r is not None and float(btc_r) > thr:
                n_skip_day_flow += 1
                return []
            return [("short", int(max_slots))]
        if day_flow == "block_both_up":
            eth_r = eth_prior_day_ret(day)
            if (
                btc_r is not None
                and eth_r is not None
                and float(btc_r) > thr
                and float(eth_r) > thr
            ):
                n_skip_day_flow += 1
                return []
            return [("short", int(max_slots))]
        if day_flow == "short_if_down":
            # Only short after a down day of at least thr (thr=0 → any BTC down).
            if btc_r is None or float(btc_r) >= -thr + 1e-15:
                n_skip_day_flow += 1
                return []
            return [("short", int(max_slots))]
        if day_flow == "short_if_both_down":
            eth_r = eth_prior_day_ret(day)
            if (
                btc_r is None
                or eth_r is None
                or float(btc_r) >= -thr + 1e-15
                or float(eth_r) >= -thr + 1e-15
            ):
                n_skip_day_flow += 1
                return []
            return [("short", int(max_slots))]
        if day_flow == "short_if_hour_or_down":
            # Prior completed hour: BTC or ETH red (close < open) → allow short.
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0 or not prior_hour_btc_or_eth_down(ts):
                n_skip_day_flow += 1
                return []
            return [("short", int(max_slots))]
        if day_flow == "hour_red_short_or_green_long_losers":
            # Red hour → short losers; else green hour → long losers; else flat.
            # Prefer short when mixed (BTC red / ETH green both true via OR).
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            if prior_hour_btc_or_eth_down(ts):
                return [("short", int(max_slots))]
            if prior_hour_btc_or_eth_up(ts):
                return [("long", int(max_slots))]
            n_skip_day_flow += 1
            return []
        if day_flow == "hour_btc_ret":
            # Prior hour BTC green > thr → long gainers; else short losers.
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            hr = prior_hour_btc_ret(ts)
            if hr is not None and float(hr) > thr:
                hour_side_regime = "long"
            else:
                hour_side_regime = "short"
            return [(hour_side_regime, int(max_slots))]
        if day_flow in {"hour_board_count", "hour_board_count_keep"}:
            # Count openable 涨幅榜多 vs 跌幅榜空 this hour; majority wins.
            # Tie: flip last hour side (count) or keep last (count_keep).
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            tl_l, _ = pick_targets(ts, long_board=True, entry_side="long")
            tl_s, _ = pick_targets(ts, long_board=False, entry_side="short")
            n_l, n_s = len(tl_l), len(tl_s)
            if n_l > n_s:
                hour_side_regime = "long"
            elif n_s > n_l:
                hour_side_regime = "short"
            else:
                if day_flow == "hour_board_count_keep":
                    pass  # keep hour_side_regime
                else:
                    hour_side_regime = (
                        "short" if hour_side_regime == "long" else "long"
                    )
            return [(hour_side_regime, int(max_slots))]
        if day_flow == "both_sides":
            # Opportunistic dual: no fixed long/short caps; total ≤ max_slots.
            return [("__both_free__", int(max_slots))]
        if day_flow == "both_sides_hour":
            # Same free dual book; hour color only biases score (not hard caps).
            return [("__both_free_hour__", int(max_slots))]
        if day_flow == "ma5_slope_side":
            # BTC 4H MA(5) sticky side:
            #   slope > +thr → long (上涨转多，随后横盘继续开多)
            #   slope < -thr → short (下跌达阈值平多转空，随后横盘继续开空)
            #   |slope|≤thr → 保持上一方向
            ts = int(now_ts) if now_ts is not None else 0
            if ts <= 0:
                n_skip_day_flow += 1
                return []
            slope = btc_ma5_slope_4h(ts)
            if slope is None:
                n_skip_day_flow += 1
                return []
            s = float(slope)
            if s > thr + 1e-15:
                ma5_regime = "long"
            elif s < -thr + 1e-15:
                ma5_regime = "short"
            # flat: keep ma5_regime
            side = "long" if ma5_regime == "long" else "short"
            return [(side, int(max_slots))]
        return None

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
        # range
        if range_mode == "block" or bull_mode == "block":
            if range_mode == "block":
                return regime, []
            return regime, [("short", int(max_slots))]
        if range_mode == "short":
            return regime, [("short", int(max_slots))]
        if range_mode == "long":
            if not long_allowed(day, regime):
                return regime, []
            return regime, [("long", int(max_slots))]
        # mix (default): half/half; bull_mode=block already handled above as short-only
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
        nonlocal n_enter, n_refill_mid, n_skip_sl_cool, n_skip_tp_reentry, n_skip_vol, n_skip_burst, n_skip_consec, n_skip_bounce, n_skip_up24, n_skip_short_worsen
        nonlocal n_enter_soft, n_enter_trend_half, n_enter_long, n_enter_loss_soft, n_skip_tp_burst
        nonlocal n_enter_dual_opp
        nonlocal n_skip_trail_cool, n_skip_div_entry, n_skip_div_chase, n_skip_post_red
        nonlocal n_skip_regime_tight, n_skip_prior_rally, n_skip_div_reentry
        nonlocal n_skip_btc_lag, n_skip_prior1h_against, n_skip_long_short_h
        nonlocal n_skip_max_board_rank, n_skip_prior1h_ext
        if int(now_ts) < int(fill_ok_after):
            return
        if post_red_block_today:
            n_skip_post_red += 1
            return
        if (
            day_pnl_regime_on
            and day_regime_tight_block_v
            and not _day_is_loose(int(now_ts))
        ):
            n_skip_regime_tight += 1
            return
        if day_melt_blocks(now_ts, day):
            return
        if peak_dd_blocks(now_ts, day):
            return
        if profit_lock_blocks(now_ts):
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
        # 双开：每只币占 2 槽；候选按可开 pair 数截断。
        slots_per_pick = 2 if dual_opp_v else 1
        if free_slots < slots_per_pick:
            return
        pick_slots = free_slots // slots_per_pick
        if wave_probe_v:
            if int(wave_sl_hour.get(side) or -1) == int(hour_ts):
                return
            same_legs = [
                (inst_id, leg_o)
                for inst_id, leg_o in open_legs.items()
                if str(getattr(leg_o, "side", "short") or "short").lower() == side
            ]
            if same_legs:
                green = False
                for inst_id, leg_o in same_legs:
                    px = fill_px(
                        str(getattr(leg_o, "inst", inst_id) or inst_id),
                        float(leg_o.o),
                        int(now_ts),
                    )
                    if px <= 0:
                        continue
                    if _leg_px_ret(leg_o, px) >= 0:
                        green = True
                        break
                if not green:
                    return
            else:
                pick_slots = 1
        if max_new_per_poll_n > 0:
            pick_slots = min(pick_slots, max_new_per_poll_n)
        if max_new_at_open_n > 0 and not mid:
            pick_slots = min(pick_slots, max_new_at_open_n)
        free_slots = pick_slots  # 后面候选上限按「币数」而非腿数
        if skip_entry_at_open_v and not mid:
            return
        if open_refill_delay_v > 0 and mid and (int(now_ts) % bt.HOUR_MS) < open_refill_delay_v * 1000:
            return
        # 规定：bj01 组池已 skip_board_head，下单默认再跳一次（双跳头）。
        # bj01_enter_head_skip=False 时只组池跳（探针：改振幅滤开仓等）。
        if str(regime or "") == "bj01_rev" and not bj01_enter_head_skip_v:
            head_skip = 0
        else:
            head_skip = skip_board_head_n
        if skip_head_at_open_v and not mid and str(regime or "") != "bj01_rev":
            head_skip = max(head_skip, 1)
        if defer_board_head_v and head_skip < 1:
            green = False
            for inst_id, leg_o in open_legs.items():
                if str(getattr(leg_o, "side", "short") or "short").lower() != side:
                    continue
                px = fill_px(
                    str(getattr(leg_o, "inst", inst_id) or inst_id),
                    float(leg_o.o),
                    int(now_ts),
                )
                if px <= 0:
                    continue
                if _leg_px_ret(leg_o, px) >= 0:
                    green = True
                    break
            if not green:
                head_skip = 1
        candidates: list[str] = []
        soft_top: set[str] | None = None
        if soft_block_last and in_block_last_window(now_ts, hour_ts):
            soft_top = soft_live_top_n(
                now_ts, long_board=(side == "long"), entry_side=side
            )
        skipped_head = 0
        eligible_seen = 0
        board_rank = 0
        held_real = _held_real_insts()
        for i in target_list:
            if i in held_real:
                continue
            if soft_top is not None and i not in soft_top:
                continue
            why = inst_blocked(i, now_ts)
            if why == "sl":
                n_skip_sl_cool += 1
                continue
            if why == "tp":
                n_skip_tp_reentry += 1
                continue
            if why == "trail":
                n_skip_trail_cool += 1
                continue
            board_rank += 1
            if max_board_pick_rank_n > 0 and board_rank > max_board_pick_rank_n:
                n_skip_max_board_rank += 1
                continue
            if skipped_head < head_skip:
                skipped_head += 1
                continue
            if side == "short" and skip_short_prior1h_against_on:
                vs = prior_1h_vs_side(i, int(hour_ts), side)
                if vs == "against":
                    n_skip_prior1h_against += 1
                    continue
            if side == "long" and long_require_rank_h_v > 0:
                top_sh = long_short_h_top(
                    int(hour_ts), long_require_rank_h_v, long_require_top_n_v
                )
                if i not in top_sh:
                    n_skip_long_short_h += 1
                    continue
            # invert: fill side is flipped; blag/prior1h still use D side for same coins.
            filt_side = str(side)
            if bj01_invert_entry_v and str(regime or "") == "bj01_rev":
                filt_side = "short" if filt_side.lower() == "long" else "long"
            if btc_lag_skip_thr > 0 and (
                not btc_lag_long_only_v or str(filt_side).lower() == "long"
            ):
                lead = btc_lead_5m(i, int(now_ts), filt_side)
                if lead is not None and float(lead) < -btc_lag_skip_thr + 1e-15:
                    n_skip_btc_lag += 1
                    continue
            if skip_prior1h_ext(i, int(hour_ts), filt_side):
                n_skip_prior1h_ext += 1
                continue
            eligible_seen += 1
            if skip_board_nth_n > 0 and eligible_seen == skip_board_nth_n:
                continue
            candidates.append(i)
            if len(candidates) >= free_slots:
                break
        # Optional: peek next board names past free_slots (diagnose missing fill).
        _trace_day = str(os.environ.get("BT_ENTRY_TRACE_DAY") or "").strip()
        if _trace_day and entry_trace is not None:
            _bj = datetime.fromtimestamp(int(now_ts) / 1000.0, tz=bt.BJ).strftime(
                "%Y-%m-%d"
            )
            if _bj == _trace_day:
                extras: list[dict] = []
                _held = _held_real_insts()
                for i in target_list:
                    if i in _held or i in candidates:
                        continue
                    why = inst_blocked(i, now_ts) or ""
                    extras.append({"inst": i, "blocked": why or None})
                    if len(extras) >= 5:
                        break
                entry_trace.append(
                    {
                        "kind": "poll",
                        "ts": int(now_ts),
                        "bj": datetime.fromtimestamp(
                            int(now_ts) / 1000.0, tz=bt.BJ
                        ).strftime("%Y-%m-%d %H:%M"),
                        "side": side,
                        "mid": bool(mid),
                        "free_slots": int(free_slots),
                        "open_n": len(open_legs),
                        "candidates": list(candidates),
                        "next_board": extras,
                    }
                )
        if not candidates:
            return
        locked = sum(L.margin for L in open_legs.values())
        free = max(0.0, mtm - locked)
        soft_on = soft_cap > 0 and day_sl_count >= soft_cap
        loss_soft_on = (
            loss_soft_from > 0 and int(loss_day_streak) >= int(loss_soft_from)
        )
        if fixed_slot_frac_v > 0:
            # 每仓固定：总权益（剩余+已锁保证金）× frac / max_slots。装不下整仓就少开，不把预算摊薄。
            slot_budget = mtm * fixed_slot_frac_v / float(max_slots)
            if soft_on or loss_soft_on:
                slot_budget *= soft_mult
            if tmult < 1.0:
                slot_budget *= tmult
            if slot_budget < MIN_MARGIN or free + 1e-9 < slot_budget:
                return
            n_fit = int(free // slot_budget)
            candidates = list(candidates)[:n_fit]
            if not candidates:
                return
            margin_each = float(slot_budget)
            room = margin_each * len(candidates)
        elif bj01_budget_override is not None and float(bj01_budget_override) > 0:
            if bj01_live_size_v:
                # override = 每腿定额（wave/n_plan）；不成交不重分。
                margin_each = float(bj01_budget_override)
                if soft_on or loss_soft_on:
                    margin_each *= soft_mult
                if tmult < 1.0:
                    margin_each *= tmult
                margin_each = min(margin_each, free * 0.90)
                if margin_each < MIN_MARGIN:
                    return
                slot_budget = float(margin_each)
                room = float(margin_each) * float(len(candidates))
            else:
                # 本波用当时剩余可用权益均摊（不预分 0/1 半仓）。
                wave_budget = min(float(bj01_budget_override), free * 0.90)
                if soft_on or loss_soft_on:
                    wave_budget *= soft_mult
                if tmult < 1.0:
                    wave_budget *= tmult
                if wave_budget < 1.0:
                    return
                slot_budget = wave_budget / float(len(candidates))
                room = wave_budget
        else:
            slot_budget = mtm * bt.EQUITY_FRAC / float(max_slots)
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
            need_slots = 2 if dual_opp_v else 1
            if len(open_legs) + need_slots > max_slots:
                break
            if side == "short" and short_skip_div_reentry_on:
                if inst in div_exit_short_day.get(day, ()):
                    n_skip_div_reentry += 1
                    continue
            if side == "short" and short_skip_prior_rally_v > 0:
                ry = _prior_rally(inst, int(now_ts))
                if ry is not None and ry >= short_skip_prior_rally_v:
                    n_skip_prior_rally += 1
                    continue
            row = target_map[inst]
            rr = float(row[1])
            o = float(row[2])
            vol24 = float(row[5]) if len(row) > 5 else 0.0
            px0 = entry_px(inst, o, now_ts)
            # Same-inst refill ≤2m after exit: if 1s miss, use exit fill px — never 1H open / 1m bar
            rex = recent_exit_px.get(inst)
            if rex is not None:
                ex_ts, ex_px, _bar_c = rex
                if int(ex_ts) <= int(now_ts) <= int(ex_ts) + 120_000:
                    if px0 <= 0 and float(ex_px or 0) > 0:
                        px0 = float(ex_px)
                    elif px0 <= 0:
                        continue
            if px0 <= 0:
                continue
            thin = min(4.0, 50e6 / max(vol24, 5e6)) if vol24 > 0 else 2.0
            px_long = px0 * (1.0 + ENTRY_SLIP * thin)
            px_short = px0 * (1.0 - ENTRY_SLIP * thin)
            px = px_long if side == "long" else px_short
            if px <= 0:
                continue
            if tp_pb_on:
                ap = float(tp_pullback_px.get(inst) or 0.0)
                need = float(tp_pullback_need.get(inst, tp_pb) or 0.0)
                if ap > 0 and need > 0:
                    if side == "long":
                        # need dip ≥ pullback from TP exit
                        if px > ap * (1.0 - need) + 1e-12:
                            n_skip_tp_reentry += 1
                            continue
                    else:
                        # short: need bounce ≥ pullback from TP exit
                        if px < ap * (1.0 + need) - 1e-12:
                            n_skip_tp_reentry += 1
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
            if (div_entry_thr_v > 0 or div_entry_max_lead_v > 0) and not (
                day_pnl_regime_on
                and _day_is_green(int(now_ts))
                and not div_keep_when_loose_v
            ):
                # Short-window follow vs majors (or legacy BJ day-open).
                # 绿日/豪放默认跳过跟/不追；div_keep_when_loose 时仍过滤。
                if div_lookback_h_v > 0:
                    maj_raw0 = _majors_ret_lookback(int(now_ts), div_lookback_h_v)
                    coin_raw0 = _inst_ret_lookback(inst, int(now_ts), div_lookback_h_v)
                else:
                    day_s = _bj_day_str(int(now_ts))
                    coin_o0 = _bj_day_first_open(inst, day_s)
                    maj_raw0 = _majors_day_ret(int(now_ts), day_s)
                    coin_raw0 = (
                        float(px) / float(coin_o0) - 1.0
                        if coin_o0 and float(coin_o0) > 0 and px > 0
                        else None
                    )
                if maj_raw0 is not None and coin_raw0 is not None:
                    ok_maj = True
                    if div_exit_min_btc_v > 0 and (
                        div_entry_thr_v > 0 or div_entry_max_lead_v > 0
                    ):
                        # Only arm lag/chase when majors moved with trade side (same window).
                        if side == "long":
                            ok_maj = float(maj_raw0) >= div_exit_min_btc_v
                        else:
                            ok_maj = float(maj_raw0) <= -div_exit_min_btc_v
                    if ok_maj:
                        side_sign0 = 1.0 if side == "long" else -1.0
                        edge0 = side_sign0 * (float(coin_raw0) - float(maj_raw0))
                        if div_entry_thr_v > 0 and edge0 < -div_entry_thr_v:
                            n_skip_div_entry += 1
                            continue
                        if div_entry_max_lead_v > 0 and edge0 > div_entry_max_lead_v:
                            n_skip_div_chase += 1
                            continue
            margin = float(margin_each)
            entry_lv = _entry_lever(int(now_ts))
            entry_mh = _entry_max_hold(int(now_ts))
            if vol24 > 0 and VOL_NOTIONAL_FRAC > 0:
                cap_m = vol24 * VOL_NOTIONAL_FRAC / max(entry_lv, 1e-9)
                if soft_on or loss_soft_on:
                    cap_m *= soft_mult
                if tmult < 1.0:
                    cap_m *= tmult
                if dual_opp_v:
                    # 两腿合计受量能帽约束
                    if cap_m < MIN_MARGIN * 2:
                        n_skip_vol += 1
                        continue
                    margin = min(margin, cap_m)
                else:
                    if cap_m < MIN_MARGIN:
                        n_skip_vol += 1
                        continue
                    margin = min(margin, cap_m)
            if dual_opp_v:
                if margin < MIN_MARGIN * 2:
                    n_skip_vol += 1
                    continue
                margin_leg = float(margin) * 0.5
            else:
                if margin < MIN_MARGIN:
                    n_skip_vol += 1
                    continue
                margin_leg = float(margin)
            btc_e = float(_btc_px_now(int(now_ts)))
            eth_e = float(_eth_px_now(int(now_ts)))
            sol_e = float(_sol_px_now(int(now_ts)))
            btc_dr = _major_ret_now("BTC-USDT-SWAP", int(now_ts), None)
            eth_dr = _major_ret_now("ETH-USDT-SWAP", int(now_ts), None)
            sol_dr = _major_ret_now("SOL-USDT-SWAP", int(now_ts), None)
            reg = str(regime or "")
            hside = str(last_hedge_flow_side or "")

            def _open_one(_side: str, _px: float, _rr: float) -> None:
                nonlocal n_enter, n_enter_long
                open_legs[_leg_key(inst, _side)] = Leg6(
                    inst=inst,
                    entry_ts=now_ts,
                    o=float(_px),
                    margin=float(margin_leg),
                    rank_ret=float(_rr),
                    side=_side,
                    peak_ts=int(now_ts),
                    lever=float(entry_lv),
                    max_hold_h=float(entry_mh),
                    btc_entry=btc_e,
                    eth_entry=eth_e,
                    sol_entry=sol_e,
                    regime=reg,
                    hedge_side=hside,
                    btc_day_ret=btc_dr,
                    eth_day_ret=eth_dr,
                    sol_day_ret=sol_dr,
                )
                n_enter += 1
                if _side == "long":
                    n_enter_long += 1

            _open_one(side, px, rr)
            if dual_opp_v:
                opp = "short" if side == "long" else "long"
                px_opp = px_short if opp == "short" else px_long
                if px_opp <= 0:
                    # 反向价无效则撤掉刚开的主腿，跳过此币
                    open_legs.pop(_leg_key(inst, side), None)
                    n_enter -= 1
                    if side == "long":
                        n_enter_long -= 1
                    n_skip_vol += 1
                    continue
                # 反向榜符号：空腿用 −rr 仅作记录
                _open_one(opp, px_opp, -float(rr) if opp == "short" else float(rr))
                n_enter_dual_opp += 1
            tp_pullback_px.pop(inst, None)
            tp_pullback_need.pop(inst, None)
            if entry_trace is not None:
                _td = str(os.environ.get("BT_ENTRY_TRACE_DAY") or "").strip()
                _bj_e = datetime.fromtimestamp(int(now_ts) / 1000.0, tz=bt.BJ).strftime(
                    "%Y-%m-%d"
                )
                if _td and _bj_e == _td:
                    entry_trace.append(
                        {
                            "kind": "enter",
                            "ts": int(now_ts),
                            "bj": datetime.fromtimestamp(
                                int(now_ts) / 1000.0, tz=bt.BJ
                            ).strftime("%Y-%m-%d %H:%M"),
                            "inst": inst,
                            "side": side,
                            "dual_opp": bool(dual_opp_v),
                            "mid": bool(mid),
                            "px": round(float(px), 8),
                            "rr": round(float(rr), 6),
                            "open_n_after": len(open_legs),
                        }
                    )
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

    def _trail_floor_px(leg: Leg6, now_ts: int) -> float | None:
        """Current trail stop px from peak (None if not armed)."""
        if not trail_on or float(leg.o or 0) <= 0:
            return None
        arm_e, gap_e, eff_gap_e = _eff_trail(int(now_ts))
        peak = float(getattr(leg, "peak_ret", 0.0) or 0.0)
        if peak < arm_e - 1e-15:
            return None
        floor = max(0.0, peak - eff_gap_e)
        side = str(getattr(leg, "side", "short") or "short").lower()
        if side == "long":
            return float(leg.o) * (1.0 + floor)
        return float(leg.o) * (1.0 - floor)

    def _still_should_trail(leg: Leg6, now_ts: int, px: float) -> bool:
        tpx = _trail_floor_px(leg, int(now_ts))
        if tpx is None or float(px or 0) <= 0:
            return False
        side = str(getattr(leg, "side", "short") or "short").lower()
        if side == "long":
            return float(px) <= float(tpx) + 1e-12
        return float(px) >= float(tpx) - 1e-12

    def process_trail_through_floor(now_ts: int, day: str) -> int:
        """Live: last already through trail floor → market close (no amend to wrong side).

        Causal fill_px; bake exit_slip into px (reason ``trail`` skips soft ret-slip).
        """
        if trail_1m_close_on or not trail_on or not open_legs:
            return 0
        n_closed = 0
        for inst, leg in list(open_legs.items()):
            tpx = _trail_floor_px(leg, int(now_ts))
            if tpx is None:
                continue
            px = fill_px(_real_inst(inst, leg), float(leg.o), int(now_ts), fetch=False)
            if px <= 0 or not _still_should_trail(leg, int(now_ts), float(px)):
                continue
            side = str(getattr(leg, "side", "short") or "short").lower()
            # Market adverse once (reason trail is PRICE_SLIPPED — bake into px).
            if float(slip) > 0:
                if side == "long":
                    px = float(px) * (1.0 - float(slip))
                else:
                    px = float(px) * (1.0 + float(slip))
            open_legs.pop(inst, None)
            _clear_trail_confirm(leg)
            if close_leg(
                leg,
                _leg_px_ret(leg, float(px)),
                "trail",
                day,
                hit_ts=int(now_ts),
            ):
                break
            n_closed += 1
        return n_closed

    def _trail_pending(leg: Leg6) -> bool:
        return int(getattr(leg, "trail_pending_ts", 0) or 0) > 0

    def _arm_trail_confirm(leg: Leg6, t_hit: int) -> int:
        """Arm time-based confirm; return confirm_ts."""
        nonlocal n_trail_confirm_arm
        c_ts = int(t_hit) + int(trail_confirm_ms)
        leg.trail_pending_ts = int(t_hit)
        leg.trail_confirm_ts = int(c_ts)
        leg.trail_confirm_streak = 0
        leg.trail_1m_checked_ts = 0
        n_trail_confirm_arm += 1
        return int(c_ts)

    def _clear_trail_confirm(leg: Leg6) -> None:
        leg.trail_pending_ts = 0
        leg.trail_confirm_ts = 0
        leg.trail_confirm_streak = 0
        leg.trail_1m_checked_ts = 0

    def _next_hit_1m_confirm(
        leg: Leg6, hour_ts: int
    ) -> tuple[int, float, str, str] | None:
        """Walk 60×1m: SL as usual; trail only after N consecutive *closes* through floor."""
        nonlocal n_intrabar
        if intrabar is None:
            return None
        rows = intrabar._hour_rows(leg.inst, "1m", int(hour_ts), fetch=True)
        if not rows:
            return None
        n_intrabar += 1
        side = str(getattr(leg, "side", "short") or "short").lower()
        is_long = side == "long"
        entry = float(leg.o)
        if entry <= 0:
            return None
        arm_e, gap_e, eff_gap_e = _eff_trail(int(hour_ts))
        peak = float(getattr(leg, "peak_ret", 0.0) or 0.0)
        sl_eff = float(sl)
        if trail_on and peak < arm_e and trail_sl_init_v > 0:
            sl_eff = float(trail_sl_init_v)
        sl_px = (
            entry * (1.0 - sl_eff)
            if is_long
            else entry * (1.0 + sl_eff)
        ) if sl_eff > 0 else None
        streak = int(getattr(leg, "trail_confirm_streak", 0) or 0)
        t_end = int(hour_ts) + bt.HOUR_MS
        for r in rows:
            try:
                t = int(float(r[0]))
                o = float(r[1])
                h = float(r[2])
                l = float(r[3])
                c = float(r[4])
            except Exception:
                continue
            if t < int(leg.entry_ts) or t >= t_end:
                continue
            # open already through SL → fill open (known first price)
            if sl_px is not None:
                if is_long and o <= sl_px:
                    leg.peak_ret = peak
                    leg.trail_confirm_streak = streak
                    return int(t), _leg_px_ret(leg, float(o)), "sl", "1m_confirm"
                if (not is_long) and o >= sl_px:
                    leg.peak_ret = peak
                    leg.trail_confirm_streak = streak
                    return int(t), _leg_px_ret(leg, float(o)), "sl", "1m_confirm"
            # wick SL: fill trigger (live stop), not 1m high/low
            if sl_px is not None:
                if is_long and l <= sl_px:
                    leg.peak_ret = peak
                    leg.trail_confirm_streak = streak
                    return int(t), _leg_px_ret(leg, float(sl_px)), "sl", "1m_confirm"
                if (not is_long) and h >= sl_px:
                    leg.peak_ret = peak
                    leg.trail_confirm_streak = streak
                    return int(t), _leg_px_ret(leg, float(sl_px)), "sl", "1m_confirm"
            # ratchet peak on this bar extremes
            if is_long:
                peak = max(peak, (h - entry) / entry)
            else:
                peak = max(peak, (entry - l) / entry)
            floor = None
            if trail_on and peak >= arm_e - 1e-15:
                floor = max(0.0, peak - eff_gap_e)
            if floor is None or c <= 0:
                streak = 0
                continue
            tpx = entry * (1.0 + floor) if is_long else entry * (1.0 - floor)
            through = (c <= tpx + 1e-12) if is_long else (c >= tpx - 1e-12)
            if through:
                streak += 1
                if streak >= int(trail_confirm_1m_n):
                    leg.peak_ret = peak
                    leg.trail_confirm_streak = 0
                    t_close = int(t) + 60_000 - 1
                    return (
                        int(t_close),
                        _leg_px_ret(leg, float(c)),
                        "trail",
                        "1m_confirm",
                    )
            else:
                streak = 0
        leg.peak_ret = peak
        leg.trail_confirm_streak = streak
        return None

    def _next_hit_trail_1m_close(
        leg: Leg6, hour_ts: int
    ) -> tuple[int, float, str, str] | None:
        """Closed-1m trail amend, matching the old live minute sample.

        During the bar the resting stop is the previous minute's floor (or the
        hard SL if not armed). Inside that minute, look up the path in the old
        order: 1s, then 5s, then 15s, then 30s. A touch of the resting stop
        fills the open if the bar opens through, otherwise the stop price.
        On 5s/15s/30s/1m, a bar that prints both sides still fills the stop
        price. A second bar whose high or low sits outside that minute's 1m
        high/low is dropped, then the next bar is tried. No new floor is armed
        inside the minute. At the minute close, peak takes the favorable
        extreme. If that close is already through the new floor, exit at the
        close. Otherwise the new floor rests.
        """
        if intrabar is None:
            return None
        from bt_intrabar import allow_1s_hist, submin_outside_1m

        rows = intrabar._hour_rows(leg.inst, "1m", int(hour_ts), fetch=True) or []
        bar_ms_sub = {"1s": 1_000, "5s": 5_000, "15s": 15_000, "30s": 30_000}
        side = str(getattr(leg, "side", "short") or "short").lower()
        is_long = side == "long"
        entry = float(leg.o)
        if entry <= 0:
            return None
        arm_e, _gap_e, eff_gap_e = _eff_trail(int(hour_ts))
        peak = float(getattr(leg, "peak_ret", 0.0) or 0.0)
        sl_eff = float(sl)
        hard_px = (
            entry * (1.0 - sl_eff) if is_long else entry * (1.0 + sl_eff)
        ) if sl_eff > 0 else None

        def _mkt(px: float) -> float:
            if float(slip) <= 0 or px <= 0:
                return float(px)
            if is_long:
                return float(px) * (1.0 - float(slip))
            return float(px) * (1.0 + float(slip))

        def _floor_px(pk: float) -> float | None:
            if not trail_on or pk < arm_e - 1e-15:
                return None
            floor = max(0.0, float(pk) - float(eff_gap_e))
            if is_long:
                return entry * (1.0 + floor)
            return entry * (1.0 - floor)

        def _through(px: float, stop: float) -> bool:
            if is_long:
                return float(px) <= float(stop) + 1e-12
            return float(px) >= float(stop) - 1e-12

        rest = _floor_px(peak)
        rest_reason = "trail" if rest is not None else "sl"
        if rest is None:
            rest = hard_px
        t_end = int(hour_ts) + bt.HOUR_MS
        by_min: dict[int, tuple[float, float, float, float]] = {}
        for r in rows:
            try:
                mt = int(float(r[0]))
                by_min[mt] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        minute_ts = [mt for mt in sorted(by_min) if int(hour_ts) <= mt < t_end]
        if not minute_ts:
            minute_ts = list(range(int(hour_ts), t_end, 60_000))

        def _stop_hit(bar_t: int, o: float, wick: float, span_ms: int) -> tuple | None:
            if rest is None:
                return None
            if _through(o, rest):
                return int(bar_t), _leg_px_ret(leg, _mkt(o)), rest_reason, "1m_close"
            if _through(wick, rest):
                t_hit = min(int(bar_t) + int(span_ms) - 1, t_end - 1)
                return (
                    int(t_hit),
                    _leg_px_ret(leg, _mkt(float(rest))),
                    rest_reason,
                    "1m_close",
                )
            return None

        for t in minute_ts:
            if t < int(leg.entry_ts) or t >= t_end:
                continue
            sub_bar = ""
            sub_rows: list | None = None
            ref_hi = float(by_min[t][1]) if t in by_min else 0.0
            ref_lo = float(by_min[t][2]) if t in by_min else 0.0
            for bar in ("1s", "5s", "15s", "30s"):
                if bar == "1s" and not allow_1s_hist(int(t)):
                    continue
                got = intrabar._window_rows(
                    leg.inst, bar, int(t), int(t) + 60_000, fetch=True
                )
                if not got:
                    continue
                if ref_hi > 0 and ref_lo > 0 and submin_outside_1m(got, ref_hi, ref_lo):
                    seen = getattr(intrabar, "_sec_drop_seen", None)
                    if seen is None:
                        seen = set()
                        intrabar._sec_drop_seen = seen
                    key = (leg.inst, bar)
                    if key not in seen:
                        seen.add(key)
                        print(
                            f"  [intrabar] drop {bar} {leg.inst} outside 1m "
                            f"hi={ref_hi} lo={ref_lo} @{int(t)}",
                            flush=True,
                        )
                    continue
                sub_bar = bar
                sub_rows = got
                break
            o = h = l = c = 0.0
            hit = None
            if sub_rows:
                span = bar_ms_sub[sub_bar]
                for sr in sub_rows:
                    try:
                        st = int(float(sr[0]))
                        so = float(sr[1])
                        sh = float(sr[2])
                        slw = float(sr[3])
                        sc = float(sr[4])
                    except Exception:
                        continue
                    if st < int(leg.entry_ts) or sc <= 0:
                        continue
                    if o <= 0:
                        o = so
                    h = max(h, sh)
                    l = slw if l <= 0 else min(l, slw)
                    c = sc
                    wick = slw if is_long else sh
                    hit = _stop_hit(st, so, wick, span)
                    if hit is not None:
                        break
            if hit is None and t in by_min and o <= 0:
                o, h, l, c = by_min[t]
                if c > 0:
                    wick = l if is_long else h
                    hit = _stop_hit(int(t), o, wick, 60_000)
            if hit is not None:
                return hit
            if t in by_min:
                o, h, l, c = by_min[t]
            if c <= 0 or h <= 0 or l <= 0:
                continue
            if is_long:
                peak = max(peak, (h - entry) / entry)
            else:
                peak = max(peak, (entry - l) / entry)
            new_px = _floor_px(peak)
            t_close = min(int(t) + 60_000 - 1, t_end - 1)
            if new_px is not None and _through(c, new_px):
                return (
                    int(t_close),
                    _leg_px_ret(leg, _mkt(c)),
                    "trail",
                    "1m_close",
                )
            if new_px is not None:
                rest = new_px
                rest_reason = "trail"
            elif hard_px is not None:
                rest = hard_px
                rest_reason = "sl"
        return None

    def next_hit(leg: Leg6, hour_ts: int) -> tuple[int, float, str, str] | None:
        nonlocal n_intrabar, n_intrabar_fallback
        if trail_1m_close_on and trail_on:
            return _next_hit_trail_1m_close(leg, int(hour_ts))
        # Confirmed-close trail: dedicated 1m walker (no arm/cancel cache loop).
        if trail_confirm_1m_n > 0 and trail_on:
            return _next_hit_1m_confirm(leg, int(hour_ts))
        side = str(getattr(leg, "side", "short") or "short").lower()
        floor = None
        sl_eff = float(sl)
        peak0 = float(getattr(leg, "peak_ret", 0.0) or 0.0)
        arm_e, gap_e, eff_gap_e = _eff_trail(int(hour_ts))
        pending = _trail_pending(leg)
        # While waiting time-confirm: only SL/liq.
        use_trail = trail_on and not pending
        if use_trail:
            peak = peak0
            if peak >= arm_e:
                floor = max(0.0, peak - eff_gap_e)
            elif trail_sl_init_v > 0:
                sl_eff = float(trail_sl_init_v)
            # Absolute trail levels from stage1 (survive VWAP rejoin).
            floor_px = float(getattr(leg, "trail_floor_px", 0.0) or 0.0)
            peak_px = float(getattr(leg, "trail_peak_px", 0.0) or 0.0)
            if floor_px > 0 and float(leg.o) > 0:
                if side == "long":
                    floor = (floor_px - float(leg.o)) / float(leg.o)
                    if peak_px > 0:
                        peak0 = max(peak0, (peak_px - float(leg.o)) / float(leg.o))
                        peak = peak0
                else:
                    floor = (float(leg.o) - floor_px) / float(leg.o)
                    if peak_px > 0:
                        peak0 = max(peak0, (float(leg.o) - peak_px) / float(leg.o))
                        peak = peak0
                if floor is not None and floor < 0:
                    floor = 0.0
                leg.peak_ret = max(float(getattr(leg, "peak_ret", 0.0) or 0.0), float(peak0))
        key = (
            leg.inst,
            int(leg.entry_ts),
            int(hour_ts),
            side,
            round(peak0, 6),
            round(sl_eff, 6),
            round(arm_e, 6) if use_trail else 0.0,
            round(eff_gap_e, 6) if use_trail else 0.0,
            None if floor is None else round(float(floor), 6),
            int(pending),
            int(bool(getattr(leg, "trail_half_done", False))),
            round(float(leg.margin), 4),
            int(getattr(leg, "trail_stage1_ts", 0) or 0),
            int(bool(getattr(leg, "trail_half_need_clear", False))),
            round(float(getattr(leg, "trail_peak_snap", 0.0) or 0.0), 6),
        )
        if key in hit_cache:
            return hit_cache[key]
        row = (maps.get(leg.inst) or {}).get(hour_ts)
        out: tuple[int, float, str, str] | None = None
        # After stage1 half: only accept a *later* touch (else same bar double-fires, rejoin=0).
        hit_entry_ts = int(leg.entry_ts)
        if trail_split_2_v and bool(getattr(leg, "trail_half_done", False)):
            s1 = int(getattr(leg, "trail_stage1_ts", 0) or 0)
            if s1 > 0:
                hit_entry_ts = max(hit_entry_ts, s1 + 1)
        if intrabar is not None:
            try:
                intrabar.liq_lever = float(_leg_lever(leg))
            except Exception:
                pass
            peak_box = [peak0]
            hit = intrabar.first_touch(
                leg.inst,
                hour_ts,
                entry=leg.o,
                entry_ts=hit_entry_ts,
                tp=tp,
                sl=sl_eff,
                hour_row=row,
                side=side,
                trail_floor=floor if use_trail else None,
                trail_arm=arm_e if use_trail else 0.0,
                trail_gap=gap_e if use_trail else 0.0,
                peak_ret=peak0,
                peak_out=peak_box,
            )
            # Do NOT write peak_box → leg.peak_ret here. next_hit foresight-walks
            # the whole hour every poll; persisting the hour-extreme peak busts
            # hit_cache (key includes peak0) and the next poll arms trail at
            # entry_ts (hold_h=0 phantom). Carry peak only via causal
            # _update_trail_peaks (closed 1m) at hour end.
            if hit is not None:
                n_intrabar += 1
                if str(hit[3]).startswith("1H_fallback"):
                    n_intrabar_fallback += 1
                out = hit
        elif row and int(leg.entry_ts) <= int(hour_ts):
            raise RuntimeError(
                f"TP/SL exit requires IntraBar 1m drill (no coarse 1H) "
                f"{leg.inst} hour={hour_ts}"
            )
        hit_cache[key] = out
        return out

    def _first_path_quality_cut(
        leg: Leg6, hour_ts: int, t_end: int
    ) -> tuple[int, float, str] | None:
        """Earliest peak-stall / mae-dom / shallow-mae / adverse-vel / grind / soft / stuck / ct (1m)."""
        if (
            peak_stall_ms <= 0
            and mae_dom_ratio_v <= 0
            and adverse_vel_bars <= 0
            and grind_exit_bars_v <= 0
            and soft_grind_bars_v <= 0
            and shallow_stuck_bars <= 0
            and ct_shape_bars <= 0
            and shallow_mae_thr_v <= 0
            and soft_peak_mae_thr_v <= 0
            and not ake_fast_on
            and not vh_exit_on
            and not park2_exit_on
            and not park4_exit_on
            and not fade3_exit_on
            and not act10_exit_on
            and not wif_exit_on
            and not aave_exit_on
            and not pnut_exit_on
            and not fart_exit_on
            and not bera_exit_on
            and not cap_exit_on
            and not dood_exit_on
            and not plat_exit_on
            and not aixbt_exit_on
        ):
            return None
        if intrabar is None or float(leg.o or 0) <= 0:
            return None
        side = str(getattr(leg, "side", "short") or "short").lower()
        is_long = side == "long"
        entry = float(leg.o)
        peak = float(getattr(leg, "peak_ret", 0.0) or 0.0)
        mae = float(getattr(leg, "mae_ret", 0.0) or 0.0)
        peak_ts = int(getattr(leg, "peak_ts", 0) or 0)
        if peak_ts <= 0:
            peak_ts = int(leg.entry_ts)
        if ake_fast_on and not bool(getattr(leg, "_ake_checked", False)):
            leg._ake_checked = True  # type: ignore[attr-defined]
            leg._ake_rip = False  # type: ignore[attr-defined]
            if is_long:
                try:
                    hh = datetime.fromtimestamp(int(leg.entry_ts) / 1000.0, tz=bt.BJ).hour
                except Exception:
                    hh = -1
                if hh == 1:
                    t_ref = int(leg.entry_ts) - 30 * 60_000
                    href = (t_ref // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
                    try:
                        pre = intrabar._hour_rows(leg.inst, "1m", int(href), fetch=False) or []
                    except Exception:
                        pre = []
                    op = None
                    for pr in pre:
                        try:
                            bt0 = int(float(pr[0]))
                            if bt0 <= t_ref < bt0 + 60_000:
                                op = float(pr[1])
                                break
                        except Exception:
                            continue
                    if op and op > 0 and (entry - op) / op >= ake_pre30_v - 1e-15:
                        leg._ake_rip = True  # type: ignore[attr-defined]
        rows: list = []
        # Stuck/CT need full path from entry hour; vel/grind/soft need prior hour near :00.
        if (
            shallow_stuck_bars > 0
            or ct_shape_bars > 0
            or ake_fast_on
            or vh_exit_on
            or park2_exit_on
            or park4_exit_on
            or fade3_exit_on
            or act10_exit_on
            or wif_exit_on
            or aave_exit_on
            or pnut_exit_on
            or fart_exit_on
            or bera_exit_on
            or cap_exit_on
            or dood_exit_on
            or plat_exit_on
            or aixbt_exit_on
        ):
            t_load = (int(leg.entry_ts) // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
            seen_h: set[int] = set()
            while t_load <= int(hour_ts):
                if int(t_load) in seen_h:
                    t_load += int(bt.HOUR_MS)
                    continue
                seen_h.add(int(t_load))
                try:
                    chunk = intrabar._hour_rows(
                        leg.inst, "1m", int(t_load), fetch=True
                    )
                except Exception:
                    chunk = None
                if chunk:
                    rows.extend(chunk)
                t_load += int(bt.HOUR_MS)
        elif (
            adverse_vel_bars > 0
            or grind_exit_bars_v > 0
            or soft_grind_bars_v > 0
        ) and int(hour_ts) > 0:
            try:
                prev = intrabar._hour_rows(
                    leg.inst, "1m", int(hour_ts) - bt.HOUR_MS, fetch=True
                )
            except Exception:
                prev = None
            if prev:
                rows.extend(prev)
            try:
                cur = intrabar._hour_rows(leg.inst, "1m", int(hour_ts), fetch=True)
            except Exception:
                cur = None
            if cur:
                rows.extend(cur)
        else:
            try:
                cur = intrabar._hour_rows(leg.inst, "1m", int(hour_ts), fetch=True)
            except Exception:
                cur = None
            if cur:
                rows.extend(cur)
        if not rows:
            return None
        if vh_exit_on and str(getattr(leg, "side", "") or "").lower() == "long":
            if not getattr(leg, "_vh_ready", False):
                leg._vh_ready = True  # type: ignore[attr-defined]
                leg._vh_pre = False  # type: ignore[attr-defined]
                leg._vh_c15 = None  # type: ignore[attr-defined]
                leg._vh_peak90 = 0.0  # type: ignore[attr-defined]
                leg._vh_best = -9.0  # type: ignore[attr-defined]
                leg._vh_h0_open = None  # type: ignore[attr-defined]
                leg._vh_h0_close = None  # type: ignore[attr-defined]
                t0 = int(leg.entry_ts)
                entry_px = float(leg.o)
                ok_pre = False
                if entry_px > 0 and intrabar is not None:
                    t0h_pre = (t0 // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
                    prior: dict[int, tuple[float, float]] = {}
                    for href in (t0h_pre - 2 * int(bt.HOUR_MS), t0h_pre - int(bt.HOUR_MS)):
                        if href < 0:
                            continue
                        try:
                            chunk = intrabar._hour_rows(leg.inst, "1m", int(href), fetch=True)
                        except Exception:
                            chunk = None
                        for pr in chunk or []:
                            try:
                                pt = int(float(pr[0]))
                                prior[pt] = (float(pr[1]), float(pr[2]))
                            except Exception:
                                continue
                    for mins in (60, 90):
                        t_pre = t0 - mins * 60_000
                        op = None
                        for dt in range(0, 3):
                            got = prior.get(t_pre - dt * 60_000)
                            if got and got[0] > 0:
                                op = got[0]
                                break
                        if op is None or op <= 0 or (entry_px - op) / op < 0.05 - 1e-15:
                            continue
                        hi = entry_px
                        tt = t_pre
                        while tt < t0:
                            got = prior.get(tt)
                            if got:
                                hi = max(hi, got[1])
                            tt += 60_000
                        if 0 <= (hi - entry_px) / entry_px <= 0.005 + 1e-15:
                            ok_pre = True
                            break
                leg._vh_pre = ok_pre  # type: ignore[attr-defined]
        park2_peak = 0.0
        park2_peak_ts = 0
        park2_mae = 0.0
        park2_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        park2_end = park2_t0m + 2 * int(bt.HOUR_MS)
        park2_decide = park2_end - 60_000
        park4_peak = 0.0
        park4_peak_ts = 0
        park4_closes: list[float] = []
        park4_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        park4_end = park4_t0m + 4 * int(bt.HOUR_MS)
        park4_decide = park4_end - 60_000
        act10_peak = 0.0
        act10_peak_ts = 0
        act10_reclaim = False
        act10_near_ts = 0
        act10_deep = 0.0
        act10_below2 = 0
        act10_re_red = 0
        act10_re_n = 0
        act10_re_prev: float | None = None
        act10_dead = False
        act10_launch60 = 0.0
        act10_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        act10_grind_ms = 4 * int(bt.HOUR_MS)
        act10_below2_min = 70
        act10_regrind_ms = int(bt.HOUR_MS)
        act10_regrind_red = 0.52
        if act10_exit_on and is_long and intrabar is not None and entry > 0:
            t_pre = int(leg.entry_ts) - 60 * 60_000
            href = (t_pre // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
            try:
                pre = intrabar._hour_rows(leg.inst, "1m", int(href), fetch=True) or []
            except Exception:
                pre = []
            for pr in pre:
                try:
                    pt = int(float(pr[0]))
                    if pt <= t_pre < pt + 60_000 and float(pr[1]) > 0:
                        act10_launch60 = float(pr[1])
                        break
                except Exception:
                    continue
            if act10_launch60 <= 0:
                href2 = href - int(bt.HOUR_MS)
                if href2 >= 0:
                    try:
                        pre2 = intrabar._hour_rows(
                            leg.inst, "1m", int(href2), fetch=True
                        ) or []
                    except Exception:
                        pre2 = []
                    for pr in pre2:
                        try:
                            pt = int(float(pr[0]))
                            if pt <= t_pre < pt + 60_000 and float(pr[1]) > 0:
                                act10_launch60 = float(pr[1])
                                break
                        except Exception:
                            continue
        f3_t0h = (int(leg.entry_ts) // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
        f3_decide = f3_t0h + 2 * int(bt.HOUR_MS) - 60_000
        f3_peak = 0.0
        f3_best = -9.0
        f3_c15 = None
        f3_h0o = None
        f3_h0c = None
        wif_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        wif_peak = 0.0
        wif_mae = 0.0
        wif_mae60 = 0.0
        wif_mae3_ts: int | None = None
        wif_reclaim = False
        wif_dead = False
        aave_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        aave_soft_end = aave_t0m + 120 * 60_000
        aave_soft_hold_m: int | None = None
        aave_soft_ok = False
        aave_dump_ts: int | None = None
        aave_reclaim = False
        aave_dead = False
        # Soft-peak clock must walk from 0 each call. Seeding with leg.peak_ret
        # (trail/prior pq) makes hold_m=1 look like first touch ≥1% → soft8 dies.
        aave_path_peak = 0.0
        # PNUT: early soft ≤15m; mae3→ease(>-2%)→first mae5 ≥600m still red.
        pnut_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        pnut_soft_end = pnut_t0m + 120 * 60_000
        pnut_soft_hold_m: int | None = None
        pnut_soft_ok = False
        pnut_path_peak = 0.0
        pnut_mae = 0.0
        pnut_mae3_seen = False
        pnut_eased = False
        pnut_mae5_first_m: int | None = None
        pnut_dead = False
        # FART: peak∈[0.5%,1%)；h1 mae≥2%；mae2后缓>−1%；mae3后禁缓>−1.5%；
        # hold≥60 mae≥5% rc≤−5%。
        fart_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        fart_path_peak = 0.0
        fart_mae = 0.0
        fart_mae_h1 = 0.0
        fart_saw_mae3 = False
        fart_ease_mae2 = False
        fart_dead = False
        # BERA short shallow-stuck grind (v5).
        bera_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        bera_peak = 0.0
        bera_mae = 0.0
        bera_h60 = 0.0
        bera_seen_mae3 = False
        bera_soft = False
        bera_soft_ts: int | None = None
        bera_soft_90120 = False
        bera_deep_m = 0
        bera_dead = False
        # CAP soft-peak waterfall (v5): peak[2%,3); after-peak close-rc≥1%;
        # hold[35,65); mae≥5% rc≤−5%. Peak≥3% cancels.
        cap_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        cap_peak = 0.0
        cap_mae = 0.0
        cap_max_rc_after: float | None = None
        cap_dead = False
        # DOOD short soft-peak reverse (v3): peak[1.8%,3) by≤15m; mae≥3%;
        # hold[10,40); mae≥5% rc≤−3%. Peak≥3% cancels.
        dood_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        dood_peak = 0.0
        dood_peak_m: int | None = None
        dood_mae = 0.0
        dood_seen_mae3 = False
        dood_dead = False
        # PLAT long overnight plateau→cliff (plat4): peak[1%,2) by≤60m;
        # hold≥360 mae<4% plateau; then mae≥4% rc≤−3%. Peak≥2% cancels.
        plat_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        plat_peak = 0.0
        plat_peak_m: int | None = None
        plat_mae = 0.0
        plat_ok = False
        plat_dead = False
        # v3b: after mae>=3%, close ever >-2% = reclaim; no-reclaim must fire by 450m; hard cap 1000m
        plat_seen_mae3 = False
        plat_reclaim3 = False
        # AIXBT short first5: path peak / first dump1 / first dump5 / max60 close-adv.
        aixbt_t0m = (int(leg.entry_ts) // 60_000) * 60_000
        aixbt_path_peak = 0.0
        aixbt_dump1: int | None = None
        aixbt_dump5: int | None = None
        aixbt_max60 = 0.0
        aixbt_reclaim_before_d5 = False
        aixbt_dead = False
        hit: tuple[int, float, str] | None = None
        rc_hist: list[tuple[int, float]] = []  # (t_bar, rc) after entry
        close_hist: list[float] = []
        touch_hist: list[float] = []
        low_hist: list[float] = []
        high_hist: list[float] = []
        prev_close: float | None = None
        grind_streak = 0
        stuck_run = 0
        noreclaim_run = 0
        ct_stuck_run = 0
        for r in rows:
            try:
                t = int(float(r[0]))
                o = float(r[1])
                h = float(r[2])
                l = float(r[3])
                c = float(r[4])
            except Exception:
                continue
            if t + 59_999 < int(leg.entry_ts):
                continue
            t_bar = min(int(t) + 59_999, int(t_end) - 1)
            if t >= int(t_end) and t >= int(hour_ts):
                break
            if is_long:
                fav = (h - entry) / entry
                adv = (entry - l) / entry
                rc = (c - entry) / entry
                reclaim = c >= entry - 1e-15
            else:
                fav = (entry - l) / entry
                adv = (h - entry) / entry
                rc = (entry - c) / entry
                reclaim = c <= entry + 1e-15
            if fav > peak + 1e-15:
                peak = float(fav)
                peak_ts = int(t)
            if adv > mae:
                mae = float(adv)
            # Consecutive worse closes (path dump), independent of entry rc.
            if prev_close is not None and float(prev_close) > 0:
                worse = (c < float(prev_close) - 1e-15) if is_long else (
                    c > float(prev_close) + 1e-15
                )
                grind_streak = (grind_streak + 1) if worse else 0
            else:
                grind_streak = 0
            prev_close = float(c)
            close_hist.append(float(c))
            if ct_shape_bars > 0 and ct_shape_max_bounce_v > 0:
                low_hist.append(float(l))
                high_hist.append(float(h))
            if ct_shape_no_touch_v:
                touch_hist.append(float(h if is_long else l))
            if reclaim:
                noreclaim_run = 0
            else:
                noreclaim_run += 1
            # CT stuck: cumulative peak still shallow + close deep enough red.
            if (
                shallow_stuck_bars > 0
                and peak < shallow_stuck_peak_cap_v - 1e-15
                and rc <= -shallow_stuck_rc_v + 1e-15
            ):
                stuck_run += 1
            else:
                stuck_run = 0
            if (
                ct_shape_bars > 0
                and peak < ct_shape_peak_cap_v - 1e-15
                and rc <= -ct_shape_stuck_rc_v + 1e-15
            ):
                ct_stuck_run += 1
            else:
                ct_stuck_run = 0
            # Only emit exits inside this hour's open window.
            in_hour = max(int(leg.entry_ts), int(hour_ts)) <= int(t_bar) < int(t_end)
            rc_hist.append((int(t_bar), float(rc)))
            if vh_exit_on and is_long and getattr(leg, "_vh_ready", False):
                hold_ms = int(t) - int(leg.entry_ts)
                t0h = (int(leg.entry_ts) // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
                if int(t) == t0h and o > 0:
                    leg._vh_h0_open = float(o)  # type: ignore[attr-defined]
                if int(t) == t0h + 59 * 60_000:
                    leg._vh_h0_close = float(c)  # type: ignore[attr-defined]
                if 0 <= hold_ms < 90 * 60_000:
                    leg._vh_peak90 = max(float(leg._vh_peak90), float(fav))  # type: ignore[attr-defined]
                    if hold_ms >= 15 * 60_000:
                        leg._vh_best = max(float(leg._vh_best), float(fav))  # type: ignore[attr-defined]
                    if hold_ms == 14 * 60_000:
                        leg._vh_c15 = float(rc)  # type: ignore[attr-defined]
            if (
                park2_exit_on
                and is_long
                and park2_t0m <= int(t) < park2_end
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                if fav > park2_peak + 1e-15:
                    park2_peak = float(fav)
                    park2_peak_ts = int(t)
                if adv > park2_mae:
                    park2_mae = float(adv)
            if (
                park4_exit_on
                and is_long
                and park4_t0m <= int(t) < park4_end
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                if fav > park4_peak + 1e-15:
                    park4_peak = float(fav)
                    park4_peak_ts = int(t)
                park4_closes.append(float(c))
            if (
                act10_exit_on
                and is_long
                and not act10_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                if fav > act10_peak + 1e-15:
                    act10_peak = float(fav)
                    act10_peak_ts = int(t)
                    act10_reclaim = False
                elif (
                    act10_peak_ts > 0
                    and int(t) > act10_peak_ts
                    and rc >= act10_peak - 1e-15
                ):
                    act10_reclaim = True
                if act10_peak >= 0.02 - 1e-15:
                    act10_dead = True
                else:
                    if float(rc) < act10_deep:
                        act10_deep = float(rc)
                    if act10_near_ts <= 0 and float(rc) <= -0.02 + 1e-15:
                        act10_below2 += 1
                    soft_ok = (
                        0.01 - 1e-15 <= act10_peak < 0.02 - 1e-15
                        and 0 <= act10_peak_ts - act10_t0m <= 2 * int(bt.HOUR_MS)
                    )
                    if (
                        act10_near_ts <= 0
                        and soft_ok
                        and act10_peak_ts > 0
                        and int(t) >= act10_peak_ts + act10_grind_ms
                        and act10_deep <= -0.02 + 1e-15
                        and act10_below2 >= act10_below2_min
                        and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
                    ):
                        act10_near_ts = int(t)
                        act10_re_red = 0
                        act10_re_n = 0
                        act10_re_prev = None
                    if act10_near_ts > 0 and int(t) > act10_near_ts:
                        act10_re_n += 1
                        if act10_re_prev is not None and float(c) < float(act10_re_prev):
                            act10_re_red += 1
                        act10_re_prev = float(c)
            if (
                wif_exit_on
                and is_long
                and not wif_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                if fav > wif_peak + 1e-15:
                    wif_peak = float(fav)
                if adv > wif_mae + 1e-15:
                    wif_mae = float(adv)
                if int(t) < wif_t0m + 60 * 60_000 and adv > wif_mae60 + 1e-15:
                    wif_mae60 = float(adv)
                if wif_mae3_ts is None and wif_mae >= 0.03 - 1e-15:
                    wif_mae3_ts = int(t)
                if float(c) >= entry - 1e-15:
                    wif_reclaim = True
                if wif_peak >= 0.005 - 1e-15 or wif_reclaim:
                    wif_dead = True
            if (
                aave_exit_on
                and is_long
                and not aave_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_a = (int(t) - aave_t0m) // 60_000 + 1
                if fav > aave_path_peak + 1e-15:
                    aave_path_peak = float(fav)
                if aave_path_peak >= 0.03 - 1e-15:
                    aave_dead = True
                if (
                    aave_soft_hold_m is None
                    and aave_path_peak >= 0.01 - 1e-15
                    and int(t) <= aave_soft_end
                ):
                    aave_soft_hold_m = int(hold_m_a)
                    if aave_soft_hold_m >= 8:
                        aave_soft_ok = True
                if aave_dump_ts is None and float(rc) <= -0.01 + 1e-15:
                    aave_dump_ts = int(t)
                if aave_dump_ts is not None and float(c) >= entry - 1e-15:
                    aave_reclaim = True
            if (
                pnut_exit_on
                and is_long
                and not pnut_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_p = (int(t) - pnut_t0m) // 60_000 + 1
                if fav > pnut_path_peak + 1e-15:
                    pnut_path_peak = float(fav)
                if adv > pnut_mae + 1e-15:
                    pnut_mae = float(adv)
                if pnut_path_peak >= 0.03 - 1e-15:
                    pnut_dead = True
                if (
                    pnut_soft_hold_m is None
                    and pnut_path_peak >= 0.01 - 1e-15
                    and int(t) <= pnut_soft_end
                ):
                    pnut_soft_hold_m = int(hold_m_p)
                    if pnut_soft_hold_m <= 15:
                        pnut_soft_ok = True
                    else:
                        pnut_dead = True
                if not pnut_mae3_seen and pnut_mae >= 0.03 - 1e-15:
                    pnut_mae3_seen = True
                if pnut_mae3_seen and float(rc) > -0.02 + 1e-15:
                    pnut_eased = True
                if pnut_mae5_first_m is None and pnut_mae >= 0.05 - 1e-15:
                    pnut_mae5_first_m = int(hold_m_p)
            if (
                fart_exit_on
                and is_long
                and not fart_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_f = (int(t) - fart_t0m) // 60_000 + 1
                if fav > fart_path_peak + 1e-15:
                    fart_path_peak = float(fav)
                if adv > fart_mae + 1e-15:
                    fart_mae = float(adv)
                if hold_m_f <= 60 and adv > fart_mae_h1 + 1e-15:
                    fart_mae_h1 = float(adv)
                if fart_path_peak >= 0.01 - 1e-15:
                    fart_dead = True
                if fart_mae >= 0.02 - 1e-15 and float(rc) > -0.01 + 1e-15:
                    fart_ease_mae2 = True
                if fart_mae >= 0.03 - 1e-15:
                    fart_saw_mae3 = True
                if fart_saw_mae3 and float(rc) > -0.015 + 1e-15:
                    fart_dead = True
            if (
                bera_exit_on
                and (not is_long)
                and not bera_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_b = (int(t) - bera_t0m) // 60_000 + 1
                if fav > bera_peak + 1e-15:
                    bera_peak = float(fav)
                if adv > bera_mae + 1e-15:
                    bera_mae = float(adv)
                if hold_m_b <= 60 and adv > bera_h60 + 1e-15:
                    bera_h60 = float(adv)
                if bera_peak >= 0.004 - 1e-15:
                    bera_dead = True
                if hold_m_b > 60 and bera_h60 < 0.03 - 1e-15:
                    bera_dead = True
                if bera_mae >= 0.03 - 1e-15:
                    bera_seen_mae3 = True
                if bera_seen_mae3 and float(rc) <= -0.03 + 1e-15:
                    bera_deep_m += 1
                    if bera_deep_m > 25:
                        bera_dead = True
                if (
                    bera_seen_mae3
                    and not bera_soft
                    and hold_m_b >= 30
                    and float(rc) > -0.02 + 1e-15
                ):
                    bera_soft = True
                    bera_soft_ts = int(t)
                if (
                    bera_seen_mae3
                    and 90 <= hold_m_b <= 120
                    and float(rc) > -0.02 + 1e-15
                ):
                    bera_soft_90120 = True
                if bera_soft and bera_mae >= 0.045 - 1e-15:
                    bera_dead = True
            if (
                cap_exit_on
                and is_long
                and not cap_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                if fav > cap_peak + 1e-15:
                    cap_peak = float(fav)
                    cap_max_rc_after = float(rc)
                elif cap_peak >= 0.02 - 1e-15:
                    if cap_max_rc_after is None or float(rc) > cap_max_rc_after + 1e-15:
                        cap_max_rc_after = float(rc)
                if adv > cap_mae + 1e-15:
                    cap_mae = float(adv)
                if cap_peak >= 0.03 - 1e-15:
                    cap_dead = True
            if (
                dood_exit_on
                and (not is_long)
                and not dood_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_d = (int(t) - dood_t0m) // 60_000 + 1
                if fav > dood_peak + 1e-15:
                    dood_peak = float(fav)
                    dood_peak_m = int(hold_m_d)
                if adv > dood_mae + 1e-15:
                    dood_mae = float(adv)
                if dood_peak >= 0.03 - 1e-15:
                    dood_dead = True
                if dood_mae >= 0.03 - 1e-15:
                    dood_seen_mae3 = True
            if (
                plat_exit_on
                and is_long
                and not plat_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                hold_m_p = (int(t) - plat_t0m) // 60_000 + 1
                if fav > plat_peak + 1e-15:
                    plat_peak = float(fav)
                    plat_peak_m = int(hold_m_p)
                if adv > plat_mae + 1e-15:
                    plat_mae = float(adv)
                if plat_peak >= 0.02 - 1e-15:
                    plat_dead = True
                if hold_m_p >= 360 and plat_mae < 0.04 - 1e-15:
                    plat_ok = True
                if plat_mae >= 0.03 - 1e-15:
                    plat_seen_mae3 = True
                if plat_seen_mae3 and float(rc) > -0.02 + 1e-15:
                    plat_reclaim3 = True
            if (
                aixbt_exit_on
                and (not is_long)
                and not aixbt_dead
                and int(t) + 59_999 >= int(leg.entry_ts)
            ):
                # short close-adv = (c-entry)/entry = -rc
                hold_m_x = (int(t) - aixbt_t0m) // 60_000 + 1
                close_adv = -float(rc)
                if fav > aixbt_path_peak + 1e-15:
                    aixbt_path_peak = float(fav)
                if aixbt_path_peak >= 0.006 - 1e-15:
                    aixbt_dead = True
                if (
                    aixbt_dump1 is not None
                    and aixbt_dump5 is None
                    and float(c) <= entry + 1e-15
                ):
                    aixbt_reclaim_before_d5 = True
                    aixbt_dead = True
                if aixbt_dump1 is None and close_adv >= 0.01 - 1e-15:
                    if hold_m_x < 5 or hold_m_x > 15:
                        aixbt_dead = True
                    else:
                        aixbt_dump1 = int(hold_m_x)
                if aixbt_dump5 is None and close_adv >= 0.05 - 1e-15:
                    aixbt_dump5 = int(hold_m_x)
                    if aixbt_dump5 < 80 or aixbt_dump5 > 150:
                        aixbt_dead = True
                if hold_m_x <= 60:
                    aixbt_max60 = max(aixbt_max60, close_adv)
            if fade3_exit_on and is_long and int(t) + 59_999 >= int(leg.entry_ts):
                hold_ms_f = int(t) - int(leg.entry_ts)
                if int(t) == f3_t0h and o > 0:
                    f3_h0o = float(o)
                if int(t) == f3_t0h + 59 * 60_000:
                    f3_h0c = float(c)
                if hold_ms_f == 14 * 60_000:
                    f3_c15 = float(rc)
                if 0 <= hold_ms_f and int(t) <= f3_decide and fav > f3_peak + 1e-15:
                    f3_peak = float(fav)
                if hold_ms_f >= 15 * 60_000 and int(t) <= f3_decide and fav > f3_best + 1e-15:
                    f3_best = float(fav)
            if hit is not None or not in_hour:
                continue
            t0h_dec = (int(leg.entry_ts) // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
            decide = t0h_dec + 2 * int(bt.HOUR_MS) - 60_000
            if (
                vh_exit_on
                and is_long
                and int(t) == decide
                and bool(getattr(leg, "_vh_pre", False))
            ):
                c15 = getattr(leg, "_vh_c15", None)
                h0o = getattr(leg, "_vh_h0_open", None)
                h0c = getattr(leg, "_vh_h0_close", None)
                peak90 = float(getattr(leg, "_vh_peak90", 0.0) or 0.0)
                best = float(getattr(leg, "_vh_best", -9.0) or -9.0)
                body_neg = (
                    h0o is not None
                    and float(h0o) > 0
                    and h0c is not None
                    and float(h0c) / float(h0o) - 1.0 < 0
                )
                still_down = h0c is not None and float(c) < float(h0c)
                if (
                    c15 is not None
                    and float(c15) < 0
                    and peak90 < 0.03 - 1e-15
                    and -8 < best <= 0.005 + 1e-15
                    and body_neg
                    and still_down
                ):
                    hit = (int(t_bar), float(rc), "vh_exit")
            if (
                hit is None
                and park2_exit_on
                and is_long
                and int(t) == park2_decide
                and 0.01 - 1e-15 <= park2_peak < 0.03 - 1e-15
                and 0 <= park2_peak_ts - park2_t0m <= 30 * 60_000
                and (
                    park2_drop3_on
                    or (
                        rc > 0
                        and park2_peak - float(rc) <= 0.01 + 1e-15
                        and park2_mae <= 0.01 + 1e-15
                    )
                )
            ):
                def _mclose(minute_open: int) -> float:
                    for back in range(0, 3):
                        mt = int(minute_open) - back * 60_000
                        href = (mt // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
                        try:
                            chunk = intrabar._hour_rows(
                                "ETH-USDT-SWAP", "1m", int(href), fetch=True
                            )
                        except Exception:
                            chunk = None
                        for pr in chunk or []:
                            try:
                                if int(float(pr[0])) == mt and float(pr[4]) > 0:
                                    return float(pr[4])
                            except Exception:
                                continue
                    return 0.0

                eth0 = _mclose(park2_t0m)
                eth1 = _mclose(park2_decide)
                if eth0 > 0 and eth1 > 0 and eth1 / eth0 - 1.0 >= 0.01 - 1e-15:
                    hit = (int(t_bar), float(rc), "park2_exit")
            park4_pending = None
            if (
                hit is None
                and park4_exit_on
                and is_long
                and int(t) == park4_decide
                and 0.01 - 1e-15 <= park4_peak < 0.03 - 1e-15
                and 0 <= park4_peak_ts - park4_t0m <= 30 * 60_000
            ):
                last4 = park4_closes[-60:]
                red4 = sum(1 for i in range(1, len(last4)) if last4[i] < last4[i - 1])
                if red4 >= 30:

                    def _mclose4(minute_open: int) -> float:
                        for back in range(0, 3):
                            mt = int(minute_open) - back * 60_000
                            href = (mt // int(bt.HOUR_MS)) * int(bt.HOUR_MS)
                            try:
                                chunk = intrabar._hour_rows(
                                    "ETH-USDT-SWAP", "1m", int(href), fetch=True
                                )
                            except Exception:
                                chunk = None
                            for pr in chunk or []:
                                try:
                                    if int(float(pr[0])) == mt and float(pr[4]) > 0:
                                        return float(pr[4])
                                except Exception:
                                    continue
                        return 0.0

                    eth0 = _mclose4(park4_t0m)
                    eth1 = _mclose4(park4_decide)
                    if eth0 > 0 and eth1 > 0 and eth1 / eth0 - 1.0 >= 0:
                        park4_pending = (int(t_bar), float(rc), "park4_exit")
            f3_pending = None
            if (
                hit is None
                and fade3_exit_on
                and is_long
                and int(t) == f3_decide
                and f3_c15 is not None
                and float(f3_c15) < 0
                and 0.01 - 1e-15 <= f3_peak < 0.03 - 1e-15
                and -8.0 < f3_best <= -0.01 + 1e-15
                and f3_h0o is not None
                and float(f3_h0o) > 0
                and f3_h0c is not None
                and float(f3_h0c) / float(f3_h0o) - 1.0 < 0
                and float(c) < float(f3_h0c)
            ):
                f3_pending = (int(t_bar), float(rc), "fade3_exit")
            act10_pending = None
            if (
                hit is None
                and act10_exit_on
                and is_long
                and not act10_dead
                and act10_launch60 > 0
                and act10_near_ts > 0
                and not act10_reclaim
                and 0.01 - 1e-15 <= act10_peak < 0.02 - 1e-15
                and 0 <= act10_peak_ts - act10_t0m <= 2 * int(bt.HOUR_MS)
                and int(t) - act10_near_ts >= act10_regrind_ms - 1e-15
                and (
                    act10_re_red / max(act10_re_n - 1, 1)
                    if act10_re_n > 1
                    else 0.0
                )
                >= act10_regrind_red - 1e-15
                and float(c) <= act10_launch60 * 1.002 + 1e-12
                and float(rc) <= -0.02 + 1e-15
            ):
                act10_pending = (int(t_bar), float(rc), "act10_exit")
            wif_pending = None
            wif_grind_ok = (
                wif_mae3_ts is not None
                and (int(t) - int(wif_mae3_ts)) // 60_000 + 1 >= 600
            )
            if (
                hit is None
                and wif_exit_on
                and is_long
                and not wif_dead
                and wif_grind_ok
                and wif_peak < 0.005 - 1e-15
                and wif_mae >= 0.06 - 1e-15
                and wif_mae60 >= 0.03 - 1e-15
                and float(rc) < 0
                and not wif_reclaim
            ):
                wif_pending = (int(t_bar), float(rc), "wif_exit")
            aave_pending = None
            if (
                hit is None
                and aave_exit_on
                and is_long
                and not aave_dead
                and aave_soft_ok
                and aave_dump_ts is not None
                and not aave_reclaim
                and (int(t) - aave_t0m) // 60_000 + 1 >= 240
                and aave_path_peak < 0.03 - 1e-15
                and float(rc) <= -0.05 + 1e-15
                and float(rc) < 0
            ):
                aave_pending = (int(t_bar), float(rc), "aave_exit")
            pnut_pending = None
            if (
                hit is None
                and pnut_exit_on
                and is_long
                and not pnut_dead
                and pnut_soft_ok
                and pnut_eased
                and pnut_mae5_first_m is not None
                and pnut_mae5_first_m >= 600
                and (int(t) - pnut_t0m) // 60_000 + 1 >= pnut_mae5_first_m
                and pnut_path_peak < 0.03 - 1e-15
                and pnut_mae >= 0.05 - 1e-15
                and float(rc) < 0
            ):
                pnut_pending = (int(t_bar), float(rc), "pnut_exit")
            fart_pending = None
            if (
                hit is None
                and fart_exit_on
                and is_long
                and not fart_dead
                and fart_ease_mae2
                and fart_saw_mae3
                and fart_mae_h1 >= 0.02 - 1e-15
                and fart_path_peak >= 0.005 - 1e-15
                and fart_path_peak < 0.01 - 1e-15
                and (int(t) - fart_t0m) // 60_000 + 1 >= 60
                and fart_mae >= 0.05 - 1e-15
                and float(rc) <= -0.05 + 1e-15
            ):
                fart_pending = (int(t_bar), float(rc), "fart_exit")
            bera_pending = None
            if (
                hit is None
                and bera_exit_on
                and (not is_long)
                and not bera_dead
                and bera_soft
                and bera_soft_ts is not None
                and bera_soft_90120
                and bera_h60 >= 0.03 - 1e-15
                and bera_peak < 0.004 - 1e-15
                and bera_deep_m <= 25
                and (int(t) - bera_t0m) // 60_000 + 1 >= 120
                and (int(t) - int(bera_soft_ts)) // 60_000 >= 30
                and bera_mae >= 0.03 - 1e-15
                and bera_mae < 0.045 - 1e-15
                and float(rc) <= -0.02 + 1e-15
            ):
                bera_pending = (int(t_bar), float(rc), "bera_exit")
            cap_pending = None
            if (
                hit is None
                and cap_exit_on
                and is_long
                and not cap_dead
                and cap_peak >= 0.02 - 1e-15
                and cap_peak < 0.03 - 1e-15
                and cap_max_rc_after is not None
                and float(cap_max_rc_after) >= 0.01 - 1e-15
                and 35 <= (int(t) - cap_t0m) // 60_000 + 1 < 65
                and cap_mae >= 0.05 - 1e-15
                and float(rc) <= -0.05 + 1e-15
            ):
                cap_pending = (int(t_bar), float(rc), "cap_exit")
            dood_pending = None
            if (
                hit is None
                and dood_exit_on
                and (not is_long)
                and not dood_dead
                and dood_peak >= 0.018 - 1e-15
                and dood_peak < 0.03 - 1e-15
                and dood_peak_m is not None
                and int(dood_peak_m) <= 15
                and dood_seen_mae3
                and 10 <= (int(t) - dood_t0m) // 60_000 + 1 < 40
                and dood_mae >= 0.05 - 1e-15
                and float(rc) <= -0.03 + 1e-15
            ):
                dood_pending = (int(t_bar), float(rc), "dood_exit")
            plat_pending = None
            if (
                hit is None
                and plat_exit_on
                and is_long
                and not plat_dead
                and plat_ok
                and plat_peak >= 0.01 - 1e-15
                and plat_peak < 0.02 - 1e-15
                and plat_peak_m is not None
                and int(plat_peak_m) <= 60
                and plat_mae >= 0.04 - 1e-15
                and float(rc) <= -0.03 + 1e-15
                # v3b: hard hold cap 1000m; no-reclaim after mae3 → must fire by 450m
                and (int(t) - plat_t0m) // 60_000 + 1 <= 1000
                and (plat_reclaim3 or (int(t) - plat_t0m) // 60_000 + 1 <= 450)
            ):
                plat_pending = (int(t_bar), float(rc), "plat_exit")
            aixbt_pending = None
            if (
                hit is None
                and aixbt_exit_on
                and (not is_long)
                and not aixbt_dead
                and not aixbt_reclaim_before_d5
                and aixbt_dump1 is not None
                and 5 <= int(aixbt_dump1) <= 15
                and aixbt_max60 >= 0.035 - 1e-15
                and aixbt_path_peak < 0.006 - 1e-15
                and aixbt_dump5 is not None
                and 80 <= int(aixbt_dump5) <= 150
                and (int(t) - aixbt_t0m) // 60_000 + 1 == int(aixbt_dump5)
                and (-float(rc)) >= 0.049 - 1e-15
                and float(rc) < 0
            ):
                # Fire on the first dump5 bar itself (first close-adv≥4.9% in window).
                aixbt_pending = (int(t_bar), float(rc), "aixbt_exit")
            if hit is None and (
                ake_fast_on
                and bool(getattr(leg, "_ake_rip", False))
                and ake_fast_hold_ms
                <= int(t_bar) - int(leg.entry_ts)
                < ake_fast_hold_ms + 60_000
                and rc <= -ake_fast_close_v + 1e-15
            ):
                hit = (int(t_bar), float(rc), "ake_fast")
            elif rc < -1e-8:
                if (
                    peak_stall_ms > 0
                    and peak < peak_stall_cap_v - 1e-15
                    and int(t_bar) - int(peak_ts) >= int(peak_stall_ms)
                ):
                    hit = (int(t_bar), float(rc), "peak_stall")
                elif (
                    shallow_mae_thr_v > 0
                    and (is_long or not shallow_mae_long_only_v)
                    and peak < shallow_mae_peak_cap_v - 1e-15
                    and mae >= shallow_mae_thr_v - 1e-15
                ):
                    hit = (int(t_bar), float(rc), "shallow_mae")
                elif (
                    soft_peak_mae_thr_v > 0
                    and (is_long or not soft_peak_mae_long_only_v)
                    and peak >= soft_peak_mae_lo_v - 1e-15
                    and peak < soft_peak_mae_hi_v - 1e-15
                    and mae >= soft_peak_mae_thr_v - 1e-15
                ):
                    hit = (int(t_bar), float(rc), "soft_peak_mae")
                elif (
                    mae_dom_ratio_v > 0
                    and mae > 1e-8
                    and int(t_bar) - int(leg.entry_ts) >= int(mae_dom_min_hold_ms)
                    and (peak / mae) < mae_dom_ratio_v - 1e-15
                ):
                    hit = (int(t_bar), float(rc), "mae_dom")
                elif (
                    adverse_vel_bars > 0
                    and len(rc_hist) > adverse_vel_bars
                ):
                    rc_ago = float(rc_hist[-(adverse_vel_bars + 1)][1])
                    dump = rc_ago - float(rc)  # >0 ⇒ worsened for us
                    if dump >= adverse_vel_thr_v - 1e-15:
                        hit = (int(t_bar), float(rc), "adverse_vel")
                elif (
                    grind_exit_bars_v > 0
                    and (is_long or not grind_exit_long_only_v)
                    and grind_streak >= grind_exit_bars_v
                ):
                    hit = (int(t_bar), float(rc), "grind_exit")
                elif (
                    soft_grind_bars_v > 0
                    and (is_long or not soft_grind_long_only_v)
                    and len(close_hist) >= soft_grind_bars_v
                ):
                    win = close_hist[-soft_grind_bars_v:]
                    c0 = float(win[0])
                    if c0 > 1e-15:
                        downs = sum(
                            1
                            for i in range(1, len(win))
                            if (
                                (win[i] < win[i - 1] - 1e-15)
                                if is_long
                                else (win[i] > win[i - 1] + 1e-15)
                            )
                        )
                        net = (
                            (c0 - float(win[-1])) / c0
                            if is_long
                            else (float(win[-1]) - c0) / c0
                        )
                        if (
                            downs >= soft_grind_min_down_v
                            and net >= soft_grind_net_v - 1e-15
                        ):
                            hit = (int(t_bar), float(rc), "soft_grind")
                elif (
                    shallow_stuck_bars > 0
                    and (is_long or not shallow_stuck_long_only_v)
                    and stuck_run >= shallow_stuck_bars
                ):
                    hit = (int(t_bar), float(rc), "shallow_stuck")
                elif (
                    ct_shape_bars > 0
                    and (is_long or not ct_shape_long_only_v)
                    and peak < ct_shape_peak_cap_v - 1e-15
                    and (
                        ct_shape_min_peak_v <= 0
                        or peak >= ct_shape_min_peak_v - 1e-15
                    )
                    and noreclaim_run >= ct_shape_bars
                    and ct_stuck_run >= ct_shape_bars
                    and mae >= ct_shape_min_mae_v - 1e-15
                    and rc <= -ct_shape_close_rc_v + 1e-15
                    and int(t_bar) - int(leg.entry_ts) >= ct_shape_bars * 60_000 - 1
                    and (
                        ct_shape_min_hold_ms <= 0
                        or int(t_bar) - int(leg.entry_ts) >= ct_shape_min_hold_ms
                    )
                    and len(close_hist) >= ct_shape_bars
                ):
                    win = close_hist[-ct_shape_bars:]
                    c0 = float(win[0])
                    if c0 > 1e-15:
                        downs = sum(
                            1
                            for i in range(1, len(win))
                            if (
                                (win[i] < win[i - 1] - 1e-15)
                                if is_long
                                else (win[i] > win[i - 1] + 1e-15)
                            )
                        )
                        net = (
                            (c0 - float(win[-1])) / c0
                            if is_long
                            else (float(win[-1]) - c0) / c0
                        )
                        half = max(1, len(win) // 2)
                        w_last = win[-half:]
                        c_last0 = float(w_last[0])
                        net_last = 0.0
                        if c_last0 > 1e-15:
                            net_last = (
                                (c_last0 - float(w_last[-1])) / c_last0
                                if is_long
                                else (float(w_last[-1]) - c_last0) / c_last0
                            )
                        mae_gap = float(mae) - abs(float(rc))
                        ok_last = (
                            ct_shape_net_last_v <= 0
                            or net_last >= ct_shape_net_last_v - 1e-15
                        )
                        ok_gap = (
                            ct_shape_max_mae_gap_v <= 0
                            or mae_gap <= ct_shape_max_mae_gap_v + 1e-15
                        )
                        depth = ((-float(rc)) / float(mae)) if float(mae) > 1e-12 else 0.0
                        ok_depth = (
                            ct_shape_min_depth_v <= 0
                            or depth >= ct_shape_min_depth_v - 1e-15
                        )
                        ok_touch = True
                        if ct_shape_no_touch_v:
                            tw = touch_hist[-ct_shape_bars:]
                            if is_long:
                                ok_touch = all(px < entry - 1e-15 for px in tw)
                            else:
                                ok_touch = all(px > entry + 1e-15 for px in tw)
                        ok_bounce = True
                        if ct_shape_max_bounce_v > 0 and entry > 1e-15:
                            if len(low_hist) >= ct_shape_bars and len(win) >= ct_shape_bars:
                                lw = low_hist[-ct_shape_bars:]
                                hw = high_hist[-ct_shape_bars:]
                                if is_long:
                                    bounce = (max(win) - min(lw)) / entry
                                else:
                                    bounce = (max(hw) - min(win)) / entry
                                ok_bounce = bounce <= ct_shape_max_bounce_v + 1e-15
                            else:
                                ok_bounce = False
                        hold_ms = int(t_bar) - int(leg.entry_ts)
                        ok_max_hold = (
                            ct_shape_max_hold_ms <= 0 or hold_ms < ct_shape_max_hold_ms
                        )
                        if (
                            downs >= ct_shape_win_down_v
                            and net >= ct_shape_win_net_v - 1e-15
                            and ok_last
                            and ok_gap
                            and ok_depth
                            and ok_touch
                            and ok_bounce
                            and ok_max_hold
                        ):
                            hit = (int(t_bar), float(rc), "ct_shape")
            if hit is None and park4_pending is not None:
                hit = park4_pending
            if hit is None and f3_pending is not None:
                hit = f3_pending
            if hit is None and act10_pending is not None:
                hit = act10_pending
            if hit is None and wif_pending is not None:
                hit = wif_pending
            if hit is None and aave_pending is not None:
                hit = aave_pending
            if hit is None and pnut_pending is not None:
                hit = pnut_pending
            if hit is None and fart_pending is not None:
                hit = fart_pending
            if hit is None and bera_pending is not None:
                hit = bera_pending
            if hit is None and cap_pending is not None:
                hit = cap_pending
            if hit is None and dood_pending is not None:
                hit = dood_pending
            if hit is None and plat_pending is not None:
                hit = plat_pending
            if hit is None and aixbt_pending is not None:
                hit = aixbt_pending
        leg.mae_ret = float(mae)
        leg.peak_ts = int(peak_ts)
        # Do NOT write hour-max peak_ret when no cut fired: this walk sees the
        # whole hour (incl. future minutes vs poll time). Poisoning peak_ret
        # makes the next next_hit arm trail at entry_ts off the 1H extreme
        # (hold_h=0 phantom wins). Trail peak must come from causal next_hit.
        if hit is not None:
            leg.peak_ret = float(peak)
        return hit

    def _update_trail_peaks(hour_ts: int) -> None:
        if not trail_on or not open_legs:
            return
        # Always ratchet peak from closed 1m (causal). Never use full 1H OHLC —
        # that stamps the hour extreme onto peak_ret before trail can walk the
        # path (same hold_h=0 phantom as path_quality lookahead).
        for leg in open_legs.values():
            side = str(getattr(leg, "side", "short") or "short").lower()
            if intrabar is None:
                continue
            try:
                rows = intrabar._hour_rows(leg.inst, "1m", hour_ts, fetch=False)
            except Exception:
                rows = None
            if not rows:
                continue
            best = float(getattr(leg, "peak_ret", 0.0) or 0.0)
            for r in rows:
                try:
                    t = int(float(r[0]))
                    if t < int(leg.entry_ts):
                        continue
                    h = float(r[2])
                    l = float(r[3])
                except Exception:
                    continue
                if side == "long":
                    best = max(best, (h - leg.o) / leg.o if leg.o > 0 else 0.0)
                else:
                    best = max(best, (leg.o - l) / leg.o if leg.o > 0 else 0.0)
            leg.peak_ret = best

    def _clear_hit_cache_inst(inst: str) -> None:
        for k in list(hit_cache.keys()):
            if k and k[0] == inst:
                hit_cache.pop(k, None)

    def _try_trail_rejoins(now_ts: int, day: str) -> None:
        """After trail_half: rejoin when px recovers to stage1 *peak price* (not floor).

        Example long: peak 110 → floor 105 half; last back to 110 restores half at
        market (VWAP entry) so we do not re-book entry→floor profit on every cycle.
        Absolute peak/floor px kept until a new favorable extreme. Full flat → never.
        """
        nonlocal eq, n_trail_rejoin
        if not trail_split_2_v or not open_legs:
            return
        for inst, leg in list(open_legs.items()):
            if not bool(getattr(leg, "trail_half_done", False)):
                continue
            parked = float(getattr(leg, "trail_parked_margin", 0.0) or 0.0)
            if parked <= 0:
                continue
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(now_ts), fetch=True)
            if px <= 0:
                row = (maps.get(real) or {}).get(
                    (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
                )
                if row:
                    try:
                        px = float(row[1])
                    except Exception:
                        px = 0.0
            if px <= 0:
                continue
            ret = _leg_px_ret(leg, float(px))
            floor_snap = float(getattr(leg, "trail_floor_snap", 0.0) or 0.0)
            peak_px = float(getattr(leg, "trail_peak_px", 0.0) or 0.0)
            floor_px = float(getattr(leg, "trail_floor_px", 0.0) or 0.0)
            side_l = str(getattr(leg, "side", "short") or "short").lower()
            is_long = side_l == "long"
            # Left the floor zone (mark beyond floor px) → allow later re-break stage2.
            left_floor = False
            if floor_px > 0:
                left_floor = (px > floor_px + 1e-12) if is_long else (px < floor_px - 1e-12)
            else:
                left_floor = ret > floor_snap + 1e-12
            if bool(getattr(leg, "trail_half_need_clear", False)) and left_floor:
                leg.trail_half_need_clear = False
                _clear_hit_cache_inst(inst)
            # Rejoin only at/through the peak price from stage1 (110, not 105).
            if peak_px > 0:
                at_peak = (px >= peak_px - 1e-12) if is_long else (px <= peak_px + 1e-12)
            else:
                peak_snap = float(getattr(leg, "trail_peak_snap", 0.0) or 0.0)
                at_peak = ret + 1e-12 >= peak_snap
            if not at_peak:
                continue
            locked = sum(float(L.margin) for L in open_legs.values())
            avail = max(0.0, float(eq) - locked)
            if parked > avail + 1e-9:
                continue
            lv = float(_leg_lever(leg))
            notional = parked * lv
            fee = notional * (bt.FEE + ENTRY_SLIP)
            eq -= fee
            old_m = float(leg.margin)
            old_o = float(leg.o)
            # VWAP: remaining lot keeps old entry; restored lot enters at rejoin px.
            new_m = old_m + parked
            if new_m > 0 and old_o > 0 and px > 0:
                leg.o = (old_o * old_m + float(px) * parked) / new_m
            leg.margin = new_m
            leg.trail_parked_margin = 0.0
            leg.trail_half_done = False
            leg.trail_half_need_clear = False
            leg.trail_stage1_ts = 0
            # Keep absolute trail; refresh ret-space peak vs new avg entry.
            if peak_px > 0 and leg.o > 0:
                if is_long:
                    leg.peak_ret = max(0.0, (peak_px - leg.o) / leg.o)
                else:
                    leg.peak_ret = max(0.0, (leg.o - peak_px) / leg.o)
                leg.trail_peak_snap = float(leg.peak_ret)
                if floor_px > 0:
                    if is_long:
                        leg.trail_floor_snap = (floor_px - leg.o) / leg.o
                    else:
                        leg.trail_floor_snap = (leg.o - floor_px) / leg.o
            n_trail_rejoin += 1
            _clear_hit_cache_inst(inst)
            if keep_trades:
                trades.append(
                    {
                        "inst": inst,
                        "entry_ts": int(leg.entry_ts),
                        "exit_ts": int(now_ts),
                        "entry_bj": datetime.fromtimestamp(
                            int(leg.entry_ts) / 1000.0, bt.BJ
                        ).strftime("%Y-%m-%d %H:%M:%S"),
                        "exit_bj": datetime.fromtimestamp(
                            int(now_ts) / 1000.0, bt.BJ
                        ).strftime("%Y-%m-%d %H:%M:%S"),
                        "day": day,
                        "reason": "trail_rejoin",
                        "regime": str(getattr(leg, "regime", "") or ""),
                        "hedge_side": str(getattr(leg, "hedge_side", "") or ""),
                        "rank_ret": round(float(leg.rank_ret), 6),
                        "side": side_l,
                        "entry_px": round(float(leg.o), 8),
                        "exit_px": round(float(px), 8),
                        "px_ret": round(float(_leg_px_ret(leg, float(px))), 6),
                        "pnl": round(float(-fee), 4),
                        "margin": round(float(parked), 4),
                        "hold_h": round(
                            (int(now_ts) - int(leg.entry_ts)) / bt.HOUR_MS, 3
                        ),
                        "eq_after": round(float(eq), 4),
                        "mtm_after": round(float(mtm_eq(int(now_ts))), 4),
                        "btc_day_ret": None,
                        "eth_day_ret": None,
                        "sol_day_ret": None,
                        "btc_day_ret_exit": None,
                        "eth_day_ret_exit": None,
                        "sol_day_ret_exit": None,
                    }
                )

    for ts in stamps:
        if (blew or eq <= 0) and float(topup_floor or 0.0) <= 0:
            break
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        day = _bj_day_str(int(ts))
        if str(daily_print_tag or "").strip() and int(dt.minute) == 0 and int(dt.second) == 0:
            print(
                f"  [{daily_print_tag}] hour={dt.strftime('%Y-%m-%d %H:%M')} "
                f"eq={float(eq):.1f} open={len(open_legs)}",
                flush=True,
            )
        if trend_on:
            rg = regime_for(day)
            n_hours_by_regime[rg] = int(n_hours_by_regime.get(rg, 0)) + 1
        if prev_day is None:
            prev_day = day
            snap_mtm = float(eq)
            day_min_mtm = float(eq)
            day_start_mtm = float(eq)
            day_peak_mtm = float(eq)
            day_melted = False
            day_sl_count = 0
            day_sl_soft_armed = False
            fullbook_blocked = False
            fullbook_cond_since = None
            profit_lock_armed = False
            profit_lock_eq = 0.0
            profit_lock_saw_dip = False
            # Synced live seed: keep live sticky tight on first stamp (don't wipe).
            if _seed_tight_set:
                day_regime_tight = bool(_seed_tight_v)
            else:
                day_regime_tight = False
            day_trail_wide = bool(trail_wide_if_acct_green_v)
        elif day != prev_day:
            flush_day(prev_day, ts)
            prev_day = day
            # Apply post-red cool armed by flush of previous day.
            post_red_block_today = bool(next_day_post_red_block)
            next_day_post_red_block = False
            # 日切：侧向默认空；split/band 状态重置
            hour_side_regime = "short"
            hedge_split_locked_side = None
            hedge_split_pending_flat = False
            hedge_band_state = "S0"
            hedge_band_day_low = None
            day_regime_tight = False
            day_trail_wide = bool(trail_wide_if_acct_green_v)
            if daily_reset_cool_on:
                # BJ 00:00 reset cool CDs + hedge side; positions keep unless flat_*_bj.
                sl_cool_until.clear()
                tp_block_until.clear()
                trail_block_until.clear()
                tp_pullback_px.clear()
                tp_pullback_need.clear()
                consec_cool_until = 0
                consec_sl_streak = 0
                tp_burst_cool_until = 0
                burst_cool_until = 0
                sl_hit_ts.clear()
                tp_hit_ts.clear()
                last_hedge_flow_side = None
                hour_side_regime = "short"
                hedge_split_locked_side = None
                hedge_split_pending_flat = False
                hedge_band_state = "S0"
                hedge_band_day_low = None
            # 持仓不过夜：BJ 日切第一根开盘价平掉全部；或仅平隔夜空仓；或仅平亏损单；
            # 或跨天保留 1H，收盘不优于整点开盘再平。
            if flat_all_bj_on and open_legs:
                n_before = len(open_legs)
                flat_open_legs(day, int(ts), reason="bj_open_flat")
                n_closed = max(0, n_before - len(open_legs))
                if n_closed > 0:
                    n_bj_open_flat += 1
                    n_bj_open_flat_legs += n_closed
                bj_carry_insts.clear()
                bj_carry_hour_ts = 0
            elif flat_bj_carry_on and open_legs:
                bj_carry_insts = set(open_legs.keys())
                # carry_shift=0：审北京日 0 点那根。跟 clock_shift 时审顺延后的那根。
                bj_carry_hour_ts = int(ts) + bj01_carry_shift_h_v * bt.HOUR_MS
            elif flat_loss_bj_on and open_legs:
                n_closed = flat_open_losses(day, int(ts), reason="bj_open_flat_loss")
                if n_closed > 0:
                    n_bj_open_flat_loss += 1
                    n_bj_open_flat_loss_legs += n_closed
                bj_carry_insts.clear()
                bj_carry_hour_ts = 0
            elif flat_shorts_bj_on and open_legs:
                n_closed = flat_open_shorts(day, int(ts), reason="bj_open_flat")
                if n_closed > 0:
                    n_bj_open_flat += 1
                    n_bj_open_flat_legs += n_closed
                bj_carry_insts.clear()
                bj_carry_hour_ts = 0
            else:
                bj_carry_insts.clear()
                bj_carry_hour_ts = 0

        # Early abort on realized equity / fill-based DD (skip hourly full-book MTM).
        if stop_min_eq_on and float(eq) < min_eq_stop:
            if prev_day:
                flush_day(prev_day, ts)
            stopped_min_eq = True
            stopped_min_eq_day = prev_day or day
            break
        if stop_dd_pct > 0 and max_dd >= stop_dd_pct:
            if prev_day:
                flush_day(prev_day, ts)
            stopped_max_dd = True
            stopped_max_dd_day = prev_day or day
            # Also tag as stopped_min_eq-style ruin for older reporters.
            if not stopped_min_eq:
                stopped_min_eq = True
                stopped_min_eq_day = stopped_max_dd_day
            break

        # Mid-hour resume: seed carries opens/cools — skip hour-open calls, still define do_fills.
        cool_blocked = False
        skip_open = resume_v > int(ts)
        while True:
            if not skip_open:
                maybe_flip_flat(day, ts)
                maybe_loss_streak_flat(day, ts)
                process_peak_dd(ts, day)
                process_profit_lock(ts)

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

            if not skip_open:
                # 1) Flatten max-hold at hour OPEN (price known). Do not use this hour's H/L yet.
                # max_hold_h<=0 → no time stop (hold until TP/SL/trail/other).
                for inst, leg in list(open_legs.items()):
                    mh = float(_leg_max_hold(leg) or 0.0)
                    if mh <= 0:
                        continue
                    if ts - leg.entry_ts < mh * bt.HOUR_MS:
                        continue
                    row = (maps.get(_real_inst(inst, leg)) or {}).get(ts)
                    open_legs.pop(inst, None)
                    if row and float(row[1]) > 0:
                        if close_leg(leg, _leg_px_ret(leg, float(row[1])), "maxhold", day, hit_ts=ts):
                            break
                if blew and float(topup_floor or 0.0) <= 0:
                    break

                # 1b) Coin lagged BTC since entry → thesis break, flat (causal open/last).
                process_div_exit(ts, day)
                if blew and float(topup_floor or 0.0) <= 0:
                    break

                try_fullbook_loss(ts)
                # Majors already up → flatten overnight/residual shorts before (re)fills.
                maybe_flat_shorts_major_up(ts, day)
                maybe_flat_longs_major_reclaim_lost(ts, day)
                maybe_flat_longs_major_peak_fade(ts, day)
                maybe_flat_shorts_bounce_guard(ts, day)

            # 2) Board + fill free slots at hour OPEN (open24 + open px — causal).
            cool_blocked = False
            if cool and len(sl_hist) >= 5:
                if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                    cool_blocked = True

            def do_fills(now_ts: int, *, mid: bool) -> None:
                nonlocal n_skip_trend, n_skip_fullbook, n_enter_day_flow_long, major_reclaim_hit_day
                nonlocal n_skip_major_fade_short, major_fade_short_day, n_skip_flip_long_btc
                nonlocal n_skip_flip_long_nochase
                nonlocal last_hedge_flow_side
                nonlocal day_up_freeze_day, day_up_freeze_board, day_up_dom_ok
                nonlocal n_enter_ugs, n_enter_ugl, n_enter_ull, n_enter_uls
                nonlocal thr_no_entry_day, n_skip_thr_no_entry
                nonlocal bj01_budget_override
                nonlocal n_enter_bj01, n_skip_bj01_hour, n_skip_bj01_empty
                nonlocal n_skip_prior1h_ext
                if mid and not allow_mid:
                    return
                if cool_blocked:
                    return
                if fullbook_blocked:
                    n_skip_fullbook += 1
                    return
                maybe_flat_shorts_soft_major_up(int(now_ts), day)
                maybe_flat_shorts_major_up(int(now_ts), day)
                maybe_flat_longs_major_reclaim_lost(int(now_ts), day)
                maybe_flat_longs_major_peak_fade(int(now_ts), day)
                maybe_flat_shorts_bounce_guard(int(now_ts), day)
                process_day_melt(now_ts, day)
                process_peak_dd(now_ts, day)

                def _bj01_hour_open_ret(inst: str, hour_ts: int, lookback_h: int) -> float | None:
                    m1 = maps.get(inst) or {}
                    row = m1.get(int(hour_ts))
                    row_ref = m1.get(int(hour_ts) - int(lookback_h) * bt.HOUR_MS)
                    if not row or not row_ref:
                        return None
                    try:
                        o = float(row[1])
                        o_ref = float(row_ref[1])
                    except Exception:
                        return None
                    if o <= 0 or o_ref <= 0:
                        return None
                    return o / o_ref - 1.0

                def _bj01_prior_swing(
                    inst: str, hour_ts: int, *, want_pump: bool
                ) -> bool:
                    """大涨后… / 大跌后…：Nh 窗内曾离当前开盘更极端的一侧。"""
                    m1 = maps.get(inst) or {}
                    row_now = m1.get(int(hour_ts))
                    if not row_now:
                        return False
                    try:
                        o_now = float(row_now[1])
                    except Exception:
                        return False
                    if o_now <= 0:
                        return False
                    rh = max(2, int(rank_h or 6))
                    xs: list[float] = []
                    for k in range(1, rh + 1):
                        row = m1.get(int(hour_ts) - k * bt.HOUR_MS)
                        if not row:
                            continue
                        try:
                            o = float(row[1])
                        except Exception:
                            continue
                        if o > 0:
                            xs.append(o)
                    if not xs:
                        return False
                    if want_pump:
                        # 曾更高：从窗内高点回落到现开 → 大涨后开始跌
                        hi = max(xs)
                        return hi / o_now - 1.0 >= bj01_min_abs_v - 1e-15
                    # 曾更低：从窗内低点抬到现开 → 大跌后开始涨
                    lo = min(xs)
                    return o_now / lo - 1.0 >= bj01_min_abs_v - 1e-15

                def _bj01_pool(
                    hour_ts: int, *, long_board: bool, entry_side: str
                ) -> list[tuple[float, str, str, float, float, float, float, float]]:
                    """Live open-Nh board + 同向确认. 涨幅榜多 / 跌幅榜空。

                    返回按 score 降序的候选：
                    (score, side, inst, rr, o, h, l, vol)
                    """
                    nonlocal n_skip_prior1h_ext, n_skip_dd6, n_skip_bj01_t24
                    side = "long" if str(entry_side).lower() == "long" else "short"
                    board = board_at_hour(int(hour_ts))
                    rets = dict(board.get("rets") or {})
                    vols = dict(board.get("vols") or {})
                    if bj01_rerank_last_v:
                        prev = int(hour_ts) - int(rank_h) * bt.HOUR_MS
                        fresh: dict[str, float] = {}
                        for inst in rets:
                            last = float(_px_1m_mark(str(inst), int(now_ts)) or 0)
                            rowp = (maps.get(inst) or {}).get(int(prev))
                            try:
                                o_prev = float(rowp[1]) if rowp else 0.0
                            except Exception:
                                o_prev = 0.0
                            if last <= 0 or o_prev <= 0:
                                continue
                            fresh[str(inst)] = last / o_prev - 1.0
                        rets = fresh
                    if len(rets) < 8:
                        return []
                    vals = list(rets.values())
                    disp = (max(vals) - min(vals)) if vals else 0.0
                    min_disp = min(float(bt.GATES.get("min_disp") or 0.08), 0.04)
                    if disp < min_disp:
                        return []
                    ordered = sorted(
                        rets.items(), key=lambda x: x[1], reverse=bool(long_board)
                    )
                    min_vol = float(bt.GATES.get("min_vol") or 2e6)
                    max_abs = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
                    scored: list[
                        tuple[float, str, str, float, float, float, float, float]
                    ] = []
                    for inst, rr in ordered:
                        if inst in deny or too_young(inst, int(hour_ts)):
                            continue
                        if bj01_pool_skip_blocked_v and inst_blocked(inst, int(now_ts)):
                            continue
                        try:
                            rr_f = float(rr)
                        except Exception:
                            continue
                        ar = abs(rr_f)
                        if ar >= max_abs:
                            continue
                        if float(vols.get(inst) or 0) < min_vol:
                            continue
                        if long_board and rr_f <= 0:
                            continue
                        if (not long_board) and rr_f >= 0:
                            continue
                        if ar < bj01_min_abs_v:
                            continue
                        if bj01_t24_min_abs_v > 0:
                            # ticker 24H ≈ open(H)/open(H-24h)（与 live last/open24h 同口径）
                            t24 = _bj01_hour_open_ret(inst, int(hour_ts), 24)
                            if t24 is None or abs(float(t24)) + 1e-15 < bj01_t24_min_abs_v:
                                n_skip_bj01_t24 += 1
                                continue
                        turn = _bj01_hour_open_ret(inst, int(hour_ts), 1)
                        if turn is None:
                            continue
                        # 涨幅榜开多：近1H须已转涨；跌幅榜开空：近1H须已转跌。
                        if side == "short":
                            if turn >= -bj01_turn_thr_v - 1e-15:
                                continue
                            if not _bj01_prior_swing(inst, int(hour_ts), want_pump=True):
                                continue
                        else:
                            if turn <= bj01_turn_thr_v + 1e-15:
                                continue
                            if not _bj01_prior_swing(inst, int(hour_ts), want_pump=False):
                                continue
                        dd6_thr = skip_dd6_long if side == "long" else skip_dd6
                        if dd6_thr > 0:
                            adv = adverse_move_6h(inst, int(hour_ts), side=side)
                            if adv is not None and float(adv) >= dd6_thr - 1e-15:
                                n_skip_dd6 += 1
                                continue
                        if skip_prior1h_ext(inst, int(hour_ts), side):
                            n_skip_prior1h_ext += 1
                            continue
                        m1 = maps.get(inst) or {}
                        row = m1.get(int(hour_ts))
                        if not row:
                            continue
                        try:
                            o = float(row[1])
                            h = float(row[2])
                            l = float(row[3])
                        except Exception:
                            continue
                        if o <= 0:
                            continue
                        score = ar * (1.0 + abs(float(turn)))
                        scored.append(
                            (
                                score,
                                side,
                                inst,
                                rr_f,
                                o,
                                h,
                                l,
                                float(vols.get(inst) or 0),
                            )
                        )
                        if len(scored) >= bj01_scan_n_v:
                            break
                    scored.sort(key=lambda x: x[0], reverse=True)
                    return scored

                def _bj01_amp(rows: list) -> float:
                    return sum(abs(float(x[3])) for x in rows)

                def _bj01_enter_picks(
                    picks: list[tuple[float, str, str, float, float, float, float, float]],
                ) -> int:
                    """按 side 分组开仓；预算 = 当时剩余可用权益，按实际入选只数均摊。

                    榜上过 gate 几只就开几只，不够不降门槛硬凑。
                    已有持仓占几仓 → 本波少开几仓。
                    """
                    nonlocal bj01_budget_override, n_enter_bj01, last_hedge_flow_side
                    nonlocal n_enter_day_flow_long, n_bj01_thin_sized
                    nonlocal bj01_thin_insts
                    if not picks:
                        return 0
                    n_held = len(open_legs)
                    n_cap = _bj01_n_cap(n_held)
                    if n_cap <= 0:
                        return 0
                    # 同币只留最高分一侧；已持仓跳过；绝不回榜降门槛补位
                    best: dict[str, tuple] = {}
                    for row in picks:
                        inst = str(row[2])
                        if inst in open_legs:
                            continue
                        prev = best.get(inst)
                        if prev is None or float(row[0]) > float(prev[0]):
                            best[inst] = row
                    picks = sorted(best.values(), key=lambda x: x[0], reverse=True)
                    if bj01_entry_skip_abs_v > 0:
                        picks = [
                            p
                            for p in picks
                            if abs(float(p[3])) + 1e-15 < bj01_entry_skip_abs_v
                        ]
                    if bj01_short_min_abs_v > bj01_min_abs_v + 1e-15:
                        picks = [
                            p
                            for p in picks
                            if str(p[1]).lower() != "short"
                            or abs(float(p[3])) + 1e-15 >= bj01_short_min_abs_v
                        ]
                    if bj01_long_max_abs_v > 0:
                        picks = [
                            p
                            for p in picks
                            if str(p[1]).lower() != "long"
                            or abs(float(p[3])) + 1e-15 < bj01_long_max_abs_v
                        ]
                    picks = picks[:n_cap]
                    if not picks:
                        return 0
                    # Same names as D; flip fill side only (D short X → A long X).
                    if bj01_invert_entry_v:
                        flipped: list = []
                        for row in picks:
                            s0 = str(row[1]).lower()
                            s1 = "long" if s0 == "short" else "short"
                            flipped.append(
                                (row[0], s1, row[2], row[3], row[4], row[5], row[6], row[7])
                            )
                        picks = flipped
                    mtm = mtm_eq(int(now_ts))
                    locked = sum(float(L.margin) for L in open_legs.values())
                    free = max(0.0, float(mtm) - locked)
                    if bj01_live_size_v:
                        # 实盘：wave = min(free×0.95, free×0.9) = free×0.9
                        wave_budget = free * 0.90
                    elif bj01_size_half0_v:
                        bj_h = int(
                            datetime.fromtimestamp(int(now_ts) / 1000.0, tz=bt.BJ).hour
                        )
                        if bj_h == bj01_rule_h0:
                            # 0点：权益×0.9 留一半，try_enter 再按本波只数平分，并夹到未占用×0.9
                            wave_budget = float(mtm) * 0.90 * 0.5
                        else:
                            # 1点：剩余未占用权益×0.9，再按本波只数平分
                            wave_budget = free * 0.90
                    else:
                        # 当时还剩多少可用就用多少（×EQUITY_FRAC）；try_enter 内再与 free*0.9 取 min
                        wave_budget = free * float(bt.EQUITY_FRAC)
                    if wave_budget < 1.0:
                        return 0
                    n_plan = len(picks)
                    before_all = int(n_enter)
                    n_long = sum(1 for p in picks if p[1] == "long")
                    n_short = n_plan - n_long
                    if n_long >= n_short and n_long > 0:
                        last_hedge_flow_side = "long"
                    elif n_short > 0:
                        last_hedge_flow_side = "short"
                    live_per_leg = (
                        float(wave_budget) / float(n_plan) if bj01_live_size_v else 0.0
                    )

                    def _enter_side_rows(
                        side_rows: list, *, side: str, tmult: float, side_cap: int
                    ) -> None:
                        nonlocal bj01_budget_override, n_bj01_thin_sized
                        if not side_rows:
                            return
                        tl = [p[2] for p in side_rows]
                        tm = {
                            p[2]: (p[2], p[3], p[4], p[5], p[6], p[7]) for p in side_rows
                        }
                        if bj01_live_size_v:
                            # 每腿定额 = wave/n_plan（与实盘 n_pending 均分一致）
                            bj01_budget_override = float(live_per_leg)
                        else:
                            # 侧向预算按只数占比；缩仓只走 try_enter 的 trend_mult（禁止再乘一遍）。
                            bj01_budget_override = wave_budget * (
                                float(len(side_rows)) / float(n_plan)
                            )
                        if tmult < 1.0 - 1e-12:
                            n_bj01_thin_sized += len(side_rows)
                        try:
                            try_enter(
                                int(now_ts),
                                tl,
                                tm,
                                mid=False,
                                day=day,
                                entry_side=side,
                                trend_mult=float(tmult),
                                regime="bj01_rev",
                                side_slot_cap=int(side_cap),
                            )
                        finally:
                            bj01_budget_override = None

                    for side in ("long", "short"):
                        side_rows = [p for p in picks if p[1] == side]
                        if not side_rows:
                            continue
                        n_side_now = sum(
                            1
                            for L in open_legs.values()
                            if str(getattr(L, "side", "") or "").lower() == side
                        )
                        side_cap = int(n_side_now + len(side_rows))
                        if bj01_thin_mode_v == "size_thin" and bj01_thin_insts:
                            thin_rows = [
                                p for p in side_rows if str(p[2]) in bj01_thin_insts
                            ]
                            thick_rows = [
                                p for p in side_rows if str(p[2]) not in bj01_thin_insts
                            ]
                            _enter_side_rows(
                                thick_rows, side=side, tmult=1.0, side_cap=side_cap
                            )
                            _enter_side_rows(
                                thin_rows,
                                side=side,
                                tmult=float(bj01_thin_size_mult_v),
                                side_cap=side_cap,
                            )
                        else:
                            _enter_side_rows(
                                side_rows, side=side, tmult=1.0, side_cap=side_cap
                            )
                    got = int(n_enter) - before_all
                    if got > 0:
                        n_enter_bj01 += got
                    return got

                def _run_bj01_rev() -> bool:
                    """0/1 点开板：涨幅榜多 / 跌幅榜空。

                    一边明显更强 → 先开该边过 gate 的币；不够再用对面池过 gate 的补位。
                    差不多 → 两边合池。目标最多 n_cap；两边都合不够就少开，不降门槛。
                    开仓预算 = 当时剩余可用权益。
                    """
                    nonlocal bj01_budget_override
                    nonlocal n_enter_bj01, n_skip_bj01_hour
                    nonlocal n_skip_bj01_empty, last_hedge_flow_side, n_enter_day_flow_long
                    nonlocal n_skip_bj01_h1_h0div, n_skip_bj01_thin, n_bug_bj01_thin
                    nonlocal bj01_thin_insts
                    nonlocal bj01_sticky_side, bj01_sticky_day
                    nonlocal n_bj01_sticky_use, n_bj01_sticky_set, n_bj01_sticky_clear
                    nonlocal n_bj01_thin_skip_unrel, n_skip_bj01_next_hour_cool
                    if not bj01_rev_on:
                        return False
                    bj_h = int(
                        datetime.fromtimestamp(int(now_ts) / 1000.0, tz=bt.BJ).strftime("%H")
                    )
                    if bj_h not in bj01_hours:
                        n_skip_bj01_hour += 1
                        return True
                    wave_key = f"{day}:{bj_h}"
                    delay_until = int(bj01_wave_at_ms_v.get(wave_key) or 0)
                    if delay_until <= 0 and bj01_wave_delay_ms_v > 0:
                        _h0 = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
                        delay_until = int(_h0) + int(bj01_wave_delay_ms_v)
                    if delay_until > 0:
                        if int(now_ts) < delay_until:
                            return True
                    elif mid:
                        return True
                    if wave_key in bj01_waves_done:
                        return True
                    # H0 long adverse-flat before H1 open (div/carry/sl) → no H1.
                    # clock_shift=0 时就是 01:00 前 → 禁 1 点。
                    if (
                        bj01_skip_h1_h0_long_div_v
                        and bj_h == bj01_rule_h1
                        and str(day) in bj01_h0_long_div_days
                    ):
                        bj01_waves_done.add(wave_key)
                        n_skip_bj01_h1_h0div += 1
                        return True
                    # Day sticky: BJ cut clears; majors thr against sticky clears.
                    if bj01_day_side_sticky_v:
                        if bj01_sticky_day != str(day):
                            bj01_sticky_side = None
                            bj01_sticky_day = str(day)
                        thr_st = float(day_flow_thr or 0.01)
                        if bj01_sticky_side == "short" and _majors_thr_long(
                            thr_st, int(now_ts), str(day)
                        ):
                            bj01_sticky_side = None
                            n_bj01_sticky_clear += 1
                        elif bj01_sticky_side == "long" and _majors_thr_short(
                            thr_st, int(now_ts), str(day)
                        ):
                            bj01_sticky_side = None
                            n_bj01_sticky_clear += 1
                    bj01_waves_done.add(wave_key)
                    n_held = len(open_legs)
                    n_cap = _bj01_n_cap(n_held)
                    if n_cap <= 0:
                        return True
                    hour_ts = (int(now_ts) // bt.HOUR_MS) * bt.HOUR_MS
                    # Select with D-side gates (same coins). Flip fill side later.
                    pool_l = _bj01_pool(hour_ts, long_board=True, entry_side="long")
                    pool_s = _bj01_pool(hour_ts, long_board=False, entry_side="short")
                    # 不拿最极端的 skip_board_head 只；从下一只起仍按 n_cap 补满（对齐 A head 刀）。
                    sk = max(0, int(skip_board_head_n))
                    sk_l = sk
                    sk_s = 0 if bj01_skip_head_long_only_v else sk
                    # 主池只拿已过 gate 的前 n_cap；不够再用对面池过 gate 的补位（不降门槛）
                    top_l = pool_l[sk_l : sk_l + n_cap]
                    top_s = pool_s[sk_s : sk_s + n_cap]
                    n_l, n_s = len(top_l), len(top_s)
                    amp_l, amp_s = _bj01_amp(top_l), _bj01_amp(top_s)
                    from okxuai.f_major_up.dominate import freeze_board_side

                    def _pad_from_other(
                        primary: list,
                        other: list,
                        *,
                        want: int,
                    ) -> list:
                        """主池优先；不足则用对面池已过 gate 的按 score 补满 want。"""
                        out: list = []
                        seen: set[str] = set()
                        for row in primary:
                            inst = str(row[2])
                            if inst in seen or inst in open_legs:
                                continue
                            seen.add(inst)
                            out.append(row)
                            if len(out) >= want:
                                return out
                        rest = sorted(other, key=lambda x: x[0], reverse=True)
                        for row in rest:
                            inst = str(row[2])
                            if inst in seen or inst in open_legs:
                                continue
                            seen.add(inst)
                            out.append(row)
                            if len(out) >= want:
                                break
                        return out

                    side = freeze_board_side(
                        n_l, amp_l, n_s, amp_s, amp_ratio=bj01_dom_amp_v
                    )
                    if (
                        bj01_day_side_sticky_v
                        and bj01_sticky_side in ("long", "short")
                    ):
                        side = bj01_sticky_side
                        n_bj01_sticky_use += 1
                    elif (
                        bj01_day_side_sticky_v
                        and side in ("long", "short")
                        and bj01_sticky_side is None
                    ):
                        bj01_sticky_side = str(side)
                        bj01_sticky_day = str(day)
                        n_bj01_sticky_set += 1
                    if (
                        bj01_next_hour_cool_after_long_wash_v
                        and side == "long"
                        and wave_key in bj01_long_cool_hours
                    ):
                        n_skip_bj01_next_hour_cool += 1
                        return True
                    want_n = (
                        n_cap * 3
                        if (
                            bj01_entry_skip_abs_v > 0
                            or bj01_short_min_abs_v > bj01_min_abs_v + 1e-15
                            or bj01_long_max_abs_v > 0
                        )
                        else n_cap
                    )
                    if side == "long" and (top_l or (bj01_pad_other_v and pool_s)):
                        picks = _pad_from_other(
                            top_l, pool_s[sk_s:] if bj01_pad_other_v else [], want=want_n
                        )
                    elif side == "short" and (top_s or (bj01_pad_other_v and pool_l)):
                        picks = _pad_from_other(
                            top_s, pool_l[sk_l:] if bj01_pad_other_v else [], want=want_n
                        )
                    else:
                        # 差不多：两边合池取全局最好，仍不超过 n_cap，且每只须已过 gate
                        if bj01_mix_policy_v == "skip":
                            n_skip_bj01_empty += 1
                            return True
                        merged = list(pool_l) + list(pool_s)
                        if bj01_mix_policy_v == "no_long":
                            merged = [
                                r for r in merged if str(r[1]).lower() != "long"
                            ]
                        merged.sort(key=lambda x: x[0], reverse=True)
                        # long-only：合池时跳过的必须是多头极端（空头极端保留）
                        if bj01_skip_head_long_only_v and sk_l > 0:
                            dropped = 0
                            trimmed: list = []
                            for row in merged:
                                if dropped < sk_l and str(row[1]).lower() == "long":
                                    dropped += 1
                                    continue
                                trimmed.append(row)
                            picks = _pad_from_other(trimmed, [], want=want_n)
                        else:
                            picks = _pad_from_other(merged[sk:], [], want=want_n)
                    if not picks:
                        n_skip_bj01_empty += 1
                        return True
                    # 定边后薄头名：成交额分位对全池算（禁止对 n_cap=3 取中位）。
                    bj01_thin_insts.clear()
                    pre_picks = list(picks)
                    thin_bugs: list[str] = []
                    if bj01_thin_mode_v:
                        from okxuai.f_bj01_thin import (
                            apply_skip_mild_thin,
                            audit_thin_vol_cut,
                            thin_insts_by_vol,
                        )

                        univ = list(pool_l) + list(pool_s)
                        thin_bugs = audit_thin_vol_cut(
                            picks,
                            univ,
                            vol_pct=bj01_thin_vol_pct_v,
                            n_cap=n_cap,
                        )
                        if thin_bugs:
                            n_bug_bj01_thin += len(thin_bugs)
                            msg = (
                                f"[BUG bj01_thin] day={day} bj_h={bj_h} "
                                + "; ".join(thin_bugs)
                            )
                            print(f"  {msg}", flush=True)
                            if _thin_strict:
                                raise RuntimeError(msg)
                        if bj01_thin_mode_v == "size_thin":
                            bj01_thin_insts |= thin_insts_by_vol(
                                picks,
                                univ,
                                vol_pct=bj01_thin_vol_pct_v,
                            )
                        elif bj01_thin_mode_v == "skip_mild_thin":
                            unrel = any(
                                "thin_cut_unreliable" in str(b) for b in thin_bugs
                            )
                            if bj01_thin_skip_when_unreliable_v and unrel:
                                n_bj01_thin_skip_unrel += 1
                            else:
                                picks, n_sk = apply_skip_mild_thin(
                                    picks,
                                    pool_l=pool_l,
                                    pool_s=pool_s,
                                    n_cap=n_cap,
                                    open_insts=set(open_legs.keys()),
                                    dominate_side=side,
                                    pad_other=bj01_pad_other_v,
                                    vol_pct=bj01_thin_vol_pct_v,
                                    mild_ar=bj01_mild_ar_v,
                                )
                                n_skip_bj01_thin += int(n_sk)
                    if bj01_log_picks_v:
                        def _snap(rows: list) -> list[dict]:
                            out: list[dict] = []
                            for r in rows:
                                out.append(
                                    {
                                        "inst": str(r[2]),
                                        "side": str(r[1]),
                                        "rr": float(r[3]),
                                        "vol": float(r[7] or 0),
                                        "score": float(r[0]),
                                    }
                                )
                            return out

                        bj01_pick_log.append(
                            {
                                "day": str(day),
                                "bj_h": int(bj_h),
                                "dominate": str(side) if side else None,
                                "thin_mode": bj01_thin_mode_v or "",
                                "n_cap": int(n_cap),
                                "pre": _snap(pre_picks),
                                "post": _snap(picks),
                                "bugs": list(thin_bugs),
                            }
                        )
                    if not picks:
                        n_skip_bj01_empty += 1
                        return True
                    before_long = sum(
                        1
                        for L in open_legs.values()
                        if str(getattr(L, "side", "") or "").lower() == "long"
                    )
                    got = _bj01_enter_picks(picks)
                    after_long = sum(
                        1
                        for L in open_legs.values()
                        if str(getattr(L, "side", "") or "").lower() == "long"
                    )
                    if after_long > before_long:
                        n_enter_day_flow_long += after_long - before_long
                    if got <= 0:
                        n_skip_bj01_empty += 1
                    return True
                # do_fills priority:
                # 0) bj01_rev exclusive entry (A ledger variant)
                if _run_bj01_rev():
                    return

                def _run_jobs(jobs: list[tuple[str, int]], regime: str) -> None:
                    nonlocal n_enter_day_flow_long, n_enter_major_long
                    for side, cap in jobs:
                        if len(open_legs) >= max_slots:
                            break
                        if side == "long":
                            use_gainer_board = not long_from_losers_on
                        else:
                            use_gainer_board = False
                        # Live anytime bug: board follows day_flow side, fill always short.
                        enter_side = "short" if force_entry_short_on else side
                        tl, tm = pick_targets(
                            now_ts, long_board=use_gainer_board, entry_side=enter_side
                        )
                        before = int(n_enter)
                        try_enter(
                            now_ts,
                            tl,
                            tm,
                            mid=mid,
                            day=day,
                            entry_side=enter_side,
                            trend_mult=1.0,
                            regime=regime,
                            side_slot_cap=int(cap),
                        )
                        got = int(n_enter) - before
                        if side == "long" and got > 0 and not force_entry_short_on:
                            n_enter_day_flow_long += got
                            if regime == "major_flip_long":
                                n_enter_major_long += got
                        elif (
                            force_entry_short_on
                            and side == "long"
                            and enter_side == "short"
                            and got > 0
                        ):
                            # Counted as short enters; keep long-job counter at 0.
                            pass

                def _run_major_up_board_freeze(
                    *,
                    enabled: bool,
                    long_board: bool,
                    entry_side: str,
                    regime: str,
                    write_side_long: bool,
                ) -> int:
                    """日开涨达标 → 冻榜填仓。返回新增开仓数；未接管返回 -1。"""
                    nonlocal day_up_freeze_day, day_up_freeze_board, last_hedge_flow_side
                    if not enabled:
                        return -1
                    thr = float(day_flow_thr) if float(day_flow_thr or 0) > 0 else 0.005
                    hit = _majors_thr_long(thr, int(now_ts), day)
                    if day_up_freeze_day != day:
                        if not hit:
                            return -1
                        board = board_for_fill(int(now_ts))
                        rets = dict(board.get("rets") or {})
                        if len(rets) < 8:
                            return -1
                        day_up_freeze_board = {
                            "rets": rets,
                            "vols": dict(board.get("vols") or {}),
                        }
                        day_up_freeze_day = day
                        if write_side_long:
                            # 开多轨：写 side=long，否则 majors_align tight 会挡多
                            last_hedge_flow_side = "long"
                    if not day_up_freeze_board:
                        return -1
                    if write_side_long and str(last_hedge_flow_side or "").lower() != "long":
                        last_hedge_flow_side = "long"
                    if len(open_legs) >= max_slots:
                        return 0
                    before = int(n_enter)
                    side = "long" if str(entry_side or "").lower() == "long" else "short"
                    tl, tm = pick_targets(
                        now_ts,
                        long_board=bool(long_board),
                        entry_side=side,
                        board_rets_override=day_up_freeze_board,
                        allow_short_majors_up=(side == "short"),
                    )
                    try_enter(
                        now_ts,
                        tl,
                        tm,
                        mid=mid,
                        day=day,
                        entry_side=side,
                        trend_mult=1.0,
                        regime=regime,
                        side_slot_cap=int(max_slots),
                    )
                    return int(n_enter) - before

                def _freeze_pick_score(
                    *, long_board: bool, entry_side: str
                ) -> tuple[int, float, list[str], dict]:
                    tl, tm = pick_targets(
                        now_ts,
                        long_board=bool(long_board),
                        entry_side=str(entry_side),
                        board_rets_override=day_up_freeze_board,
                        allow_short_majors_up=(str(entry_side).lower() == "short"),
                    )
                    amp = 0.0
                    for inst in tl:
                        row = tm.get(inst)
                        if not row:
                            continue
                        try:
                            amp += abs(float(row[1]))
                        except Exception:
                            continue
                    return len(tl), amp, tl, tm

                def _run_ugl_dom() -> bool:
                    """日开涨达标后冻榜比强弱。

                    默认：涨可开明显强于跌 → 冻涨开多；本小时不过则下一小时再比。
                    dom_bidirectional：涨强开多 / 跌强开空 / 中间不开（数量≥对方且振幅>对方×ratio）。
                    """
                    nonlocal day_up_freeze_day, day_up_freeze_board, day_up_dom_ok
                    nonlocal thr_no_entry_day, n_skip_thr_no_entry, dom_block_hour
                    nonlocal n_enter_ugl, n_enter_day_flow_long, last_hedge_flow_side
                    nonlocal freeze_long_sl_day, freeze_long_sl_count, dom_wave_day, dom_filled_day
                    nonlocal dom_fill_hour, dom_fill_ts
                    from okxuai.f_major_up.dominate import (
                        freeze_board_side,
                        gainer_long_dominates,
                    )

                    thr = float(day_flow_thr) if float(day_flow_thr or 0) > 0 else 0.005
                    hit = _majors_thr_long(thr, int(now_ts), day)
                    fill_hour = datetime.fromtimestamp(
                        int(now_ts) / 1000.0, tz=bt.BJ
                    ).strftime("%Y-%m-%d %H")

                    def _dom_side_armed() -> str | None:
                        if day_up_freeze_day != day or not day_up_freeze_board:
                            return None
                        if day_up_dom_ok is True or day_up_dom_ok == "long":
                            return "long"
                        if day_up_dom_ok == "short":
                            return "short"
                        return None

                    # Already dominate-armed for the BJ day → keep freeze board.
                    armed = _dom_side_armed()
                    if armed is None:
                        # Same hour already non-dominate → skip until next hour.
                        if day_up_dom_ok is False and dom_block_hour == fill_hour:
                            n_skip_thr_no_entry += 1
                            return True
                        if not hit:
                            return False
                        board = board_for_fill(int(now_ts))
                        rets = dict(board.get("rets") or {})
                        if len(rets) < 8:
                            return False
                        # Score against the candidate hour board (not a prior freeze).
                        probe = {
                            "rets": rets,
                            "vols": dict(board.get("vols") or {}),
                        }
                        saved_board = day_up_freeze_board
                        day_up_freeze_board = probe
                        try:
                            n_l, amp_l, _tl_l, _tm_l = _freeze_pick_score(
                                long_board=True, entry_side="long"
                            )
                            n_s, amp_s, _tl_s, _tm_s = _freeze_pick_score(
                                long_board=False, entry_side="short"
                            )
                        finally:
                            day_up_freeze_board = saved_board
                        side: str | None = None
                        if dom_bidirectional_v:
                            side = freeze_board_side(
                                n_l,
                                amp_l,
                                n_s,
                                amp_s,
                                amp_ratio=dom_amp_ratio_v,
                            )
                        elif gainer_long_dominates(
                            n_l,
                            amp_l,
                            n_s,
                            amp_s,
                            amp_ratio=dom_amp_ratio_v,
                            count_margin=dom_count_margin_v,
                        ):
                            side = "long"
                        if side in {"long", "short"}:
                            day_up_freeze_board = probe
                            day_up_freeze_day = day
                            day_up_dom_ok = side if dom_bidirectional_v else True
                            last_hedge_flow_side = side
                            freeze_long_sl_day = day
                            freeze_long_sl_count = 0
                            dom_block_hour = None
                            armed = side
                        else:
                            day_up_dom_ok = False
                            dom_block_hour = fill_hour
                            n_skip_thr_no_entry += 1
                            return True

                    if armed not in {"long", "short"} or not day_up_freeze_board:
                        return False
                    if ugl_dom_one_wave_v and dom_wave_day == day:
                        return True
                    if ugl_dom_hour_fill_v and dom_fill_hour == fill_hour:
                        return True
                    if (
                        ugl_dom_fill_gap_min_v > 0
                        and dom_fill_ts > 0
                        and int(now_ts) < dom_fill_ts + int(ugl_dom_fill_gap_min_v * 60_000)
                    ):
                        return True
                    if ugl_dom_stop_red_v:
                        start_eq = float(day_start_mtm or 0.0)
                        if start_eq > 0:
                            try:
                                mark = float(mtm_eq(int(now_ts), clamp_band=False))
                            except Exception:
                                mark = float(eq)
                            floor = start_eq * (1.0 - ugl_dom_stop_red_frac_v)
                            if mark < floor - 1e-9:
                                return True
                    if ugl_dom_recheck_v and dom_filled_day == day:
                        saved_board = day_up_freeze_board
                        live = board_for_fill(int(now_ts))
                        day_up_freeze_board = {
                            "rets": dict(live.get("rets") or {}),
                            "vols": dict(live.get("vols") or {}),
                        }
                        try:
                            n_l, amp_l, _tl_l, _tm_l = _freeze_pick_score(
                                long_board=True, entry_side="long"
                            )
                            n_s, amp_s, _tl_s, _tm_s = _freeze_pick_score(
                                long_board=False, entry_side="short"
                            )
                            if dom_bidirectional_v:
                                still_side = freeze_board_side(
                                    n_l,
                                    amp_l,
                                    n_s,
                                    amp_s,
                                    amp_ratio=dom_amp_ratio_v,
                                )
                                still = still_side == armed
                            else:
                                still = gainer_long_dominates(
                                    n_l,
                                    amp_l,
                                    n_s,
                                    amp_s,
                                    amp_ratio=dom_amp_ratio_v,
                                    count_margin=dom_count_margin_v,
                                )
                        finally:
                            day_up_freeze_board = saved_board
                        if not still:
                            return True

                    if str(last_hedge_flow_side or "").lower() != armed:
                        last_hedge_flow_side = armed
                    if len(open_legs) >= max_slots:
                        return True
                    before = int(n_enter)
                    use_long = armed == "long"
                    tl, tm = pick_targets(
                        now_ts,
                        long_board=use_long,
                        entry_side=armed,
                        board_rets_override=day_up_freeze_board,
                        allow_short_majors_up=(not use_long),
                    )
                    try_enter(
                        now_ts,
                        tl,
                        tm,
                        mid=mid,
                        day=day,
                        entry_side=armed,
                        trend_mult=1.0,
                        regime=str(major_up_pol.regime or "ugl_dom"),
                        side_slot_cap=int(max_slots),
                    )
                    got = int(n_enter) - before
                    if got > 0:
                        n_enter_ugl += got
                        if use_long:
                            n_enter_day_flow_long += got
                        dom_filled_day = day
                        dom_fill_hour = fill_hour
                        dom_fill_ts = int(now_ts)
                        if ugl_dom_one_wave_v:
                            dom_wave_day = day
                    return True

                def _run_freeze_policy() -> bool:
                    """Dispatch freeze side-track from exclusive major_up_pol.spec."""
                    nonlocal n_enter_ugs, n_enter_ugl, n_enter_ull, n_enter_uls, n_enter_day_flow_long
                    if not major_up_pol.freeze:
                        return False
                    if bool(getattr(major_up_pol, "dominate_gainer_vs_loser", False)):
                        return _run_ugl_dom()
                    got = _run_major_up_board_freeze(
                        enabled=True,
                        long_board=bool(major_up_pol.long_board),
                        entry_side=str(major_up_pol.entry_side),
                        regime=str(major_up_pol.regime or major_up_pol.kind),
                        write_side_long=bool(major_up_pol.write_side_long),
                    )
                    if got < 0:
                        return False
                    if got > 0:
                        if major_up_pol.kind == "ugs":
                            n_enter_ugs += got
                        elif major_up_pol.kind == "ugl":
                            n_enter_ugl += got
                            n_enter_day_flow_long += got
                        elif major_up_pol.kind == "ull":
                            n_enter_ull += got
                            n_enter_day_flow_long += got
                        elif major_up_pol.kind == "uls":
                            n_enter_uls += got
                    return True

                def _run_major_up_thr_no_entry() -> bool:
                    """基线：日开涨达标 → BJ 当日禁开。True=已接管。

                    thr_no_entry_short_reopen：达标停开后，主流跌回空阈值则只开空。
                    """
                    nonlocal thr_no_entry_day, n_skip_thr_no_entry, last_hedge_flow_side
                    if not major_up_thr_no_entry_on:
                        return False
                    thr = float(day_flow_thr) if float(day_flow_thr or 0) > 0 else 0.005
                    hit = _majors_thr_long(thr, int(now_ts), day)
                    if thr_no_entry_day != day:
                        if not hit:
                            return False
                        thr_no_entry_day = day
                    if thr_no_entry_short_reopen_v and _majors_thr_short(thr, int(now_ts), day):
                        if str(last_hedge_flow_side or "").lower() != "short":
                            last_hedge_flow_side = "short"
                        _run_jobs([("short", int(max_slots))], "thr_short_reopen")
                        return True
                    n_skip_thr_no_entry += 1
                    return True

                def _run_both_free(*, hour_bias: bool) -> None:
                    """Fill free slots from short-weak + long-strong by |ret| (no side caps)."""
                    nonlocal n_enter_day_flow_long
                    if len(open_legs) >= max_slots:
                        return
                    tl_s, tm_s = pick_targets(
                        now_ts, long_board=False, entry_side="short"
                    )
                    tl_l, tm_l = pick_targets(
                        now_ts, long_board=True, entry_side="long"
                    )
                    prefer = ""
                    if hour_bias:
                        if prior_hour_btc_or_eth_down(int(now_ts)):
                            prefer = "short"
                        elif prior_hour_btc_or_eth_up(int(now_ts)):
                            prefer = "long"
                    scored: list[tuple[float, str, str, dict]] = []
                    for inst in tl_s:
                        row = tm_s.get(inst)
                        if not row:
                            continue
                        sc = abs(float(row[1]))
                        if prefer == "short":
                            sc *= 1.25
                        elif prefer == "long":
                            sc *= 0.85
                        scored.append((sc, "short", inst, tm_s))
                    for inst in tl_l:
                        row = tm_l.get(inst)
                        if not row:
                            continue
                        sc = abs(float(row[1]))
                        if prefer == "long":
                            sc *= 1.25
                        elif prefer == "short":
                            sc *= 0.85
                        scored.append((sc, "long", inst, tm_l))
                    scored.sort(key=lambda x: (-x[0], x[2]))
                    seen: set[str] = set()
                    for _sc, side, inst, tm in scored:
                        if len(open_legs) >= max_slots:
                            break
                        if inst in seen or inst in open_legs:
                            continue
                        seen.add(inst)
                        before = int(n_enter)
                        try_enter(
                            now_ts,
                            [inst],
                            tm,
                            mid=mid,
                            day=day,
                            entry_side=side,
                            trend_mult=1.0,
                            regime="day_flow",
                            side_slot_cap=None,
                        )
                        got = int(n_enter) - before
                        if side == "long" and got > 0:
                            n_enter_day_flow_long += got

                # do_fills priority (do not reorder — ledger parity):
                # exclusive major_up_pol from okxuai.f_major_up (one kind per run)
                # 1) freeze tracks ugs|ugl|ull|uls|ugl_dom
                # 2) 1s thr_no_entry
                # 3) flip_long 停开（不写多、不下多单；若仍开着）
                # 4) day_flow / hedge
                if _run_freeze_policy():
                    return
                if _run_major_up_thr_no_entry():
                    return

                # 涨过日开、多阈值尚未接管：停开。不写 side=long，不下多单，跳过 day_flow。
                if major_peak_fade_force_short_v and major_fade_short_day == day:
                    n_skip_major_fade_short += 1
                elif major_flip_long_on:
                    rets24 = None
                    if major_ref == "board_rank":
                        board = board_for_fill(int(now_ts))
                        rets24 = dict(board.get("rets") or {})
                    if shorts_blocked_by_major(int(now_ts), day, rets24):
                        btc_ok = True
                        if major_flip_long_min_btc_v > 0:
                            btc_r = _major_ret_now("BTC-USDT-SWAP", int(now_ts), rets24)
                            if btc_r is None or float(btc_r) <= major_flip_long_min_btc_v:
                                btc_ok = False
                                n_skip_flip_long_btc += 1
                        if btc_ok:
                            major_reclaim_hit_day = day
                            n_skip_flip_long_nochase += 1
                            return

                maybe_hedge_band_step(day, int(now_ts))
                df_jobs = day_flow_jobs(day, now_ts=int(now_ts))
                if df_jobs is not None:
                    # After peak-fade: force short jobs for rest of BJ day
                    if major_peak_fade_force_short_v and major_fade_short_day == day:
                        n_skip_major_fade_short += 1
                        df_jobs = [("short", int(max_slots))]
                    maybe_ma5_flip_flat(day, int(now_ts), df_jobs)
                    maybe_split_lock_flat(day, int(now_ts))
                    if df_jobs and str(df_jobs[0][0]).startswith("__both_free"):
                        _run_both_free(hour_bias="hour" in str(df_jobs[0][0]))
                    else:
                        if (
                            df_jobs
                            and hedge_flip_free_n > 0
                            and not str(day_flow).startswith("hedge_band_day_open")
                            and not str(df_jobs[0][0]).startswith("__")
                        ):
                            maybe_hedge_flip_reclaim(str(df_jobs[0][0]), day, int(now_ts))
                        _run_jobs(df_jobs, "day_flow")
                    return
                if trend_dir_on:
                    regime, jobs = dir_side_jobs(day)
                    _run_jobs(jobs, regime)
                    return
                side, tmult, trend_blocked, regime = plan_entry(day)
                if trend_blocked:
                    n_skip_trend += 1
                    return
                if side == "long":
                    use_gainer_board = not long_from_losers_on
                else:
                    use_gainer_board = False
                enter_side = "short" if force_entry_short_on else side
                tl, tm = pick_targets(
                    now_ts, long_board=use_gainer_board, entry_side=enter_side
                )
                try_enter(
                    now_ts,
                    tl,
                    tm,
                    mid=mid,
                    day=day,
                    entry_side=enter_side,
                    trend_mult=tmult,
                    regime=regime,
                )

            if not skip_open:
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
            break

        # Blew during hour-open (while-True only exited inner); stop stamps loop.
        if blew and float(topup_floor or 0.0) <= 0:
            break

        # 3) Path + poll_ms polls. After TP/SL wait exactly poll_ms (may be next hour).
        # Cap at t1 when set (live↔BT reconcile: only through "now", not hour foresight).
        t_end = int(ts) + bt.HOUR_MS
        if t1 is not None:
            t_end = min(int(t_end), int(t1))
        if t_end <= int(ts):
            continue
        span = win_ms if win_ms > 0 else bt.HOUR_MS
        n_polls = max(1, span // poll_ms)
        grid = [ts + poll_ms * i for i in range(1, n_polls)]
        grid = [p for p in grid if p < t_end and in_entry_window(p, ts)]
        if resume_v > int(ts):
            grid = [p for p in grid if int(p) > resume_v]
        extra = [p for p in pending_polls if ts <= p < t_end]
        if resume_v > int(ts):
            extra = [p for p in extra if int(p) > resume_v]
        for _wt in bj01_wave_at_ms_v.values():
            if int(ts) < int(_wt) < int(t_end):
                extra.append(int(_wt))
        if bj01_wave_delay_ms_v > 0:
            _dt = int(ts) + int(bj01_wave_delay_ms_v)
            if int(ts) < _dt < int(t_end):
                extra.append(_dt)
        pending_polls = [p for p in pending_polls if p >= t_end]
        polls = sorted(set(grid + extra))
        poll_i = 0
        div_poll_i = 0
        for _ in range(len(polls) + 64):
            if blew or eq <= 0:
                break
            events: list[tuple[int, str, float, str]] = []
            for inst, leg in open_legs.items():
                hit = next_hit(leg, ts)
                if hit is None:
                    continue
                t_hit, ret, reason, _src = hit
                _hit_lo = max(int(leg.entry_ts), int(ts))
                if resume_v > int(ts):
                    _hit_lo = max(_hit_lo, int(resume_v))
                if t_hit < _hit_lo or t_hit >= t_end:
                    continue
                # Time-confirm only: first trail touch arms wait (1m-confirm exits directly).
                if (
                    trail_confirm_ms > 0
                    and trail_confirm_1m_n <= 0
                    and str(reason) == "trail"
                    and not _trail_pending(leg)
                ):
                    _arm_trail_confirm(leg, int(t_hit))
                    continue
                # Half just taken at floor: stay half until px leaves floor zone or
                # recovers to peak_snap (rejoin). Do not stage2 on same through.
                if (
                    trail_split_2_v
                    and str(reason) == "trail"
                    and bool(getattr(leg, "trail_half_done", False))
                    and bool(getattr(leg, "trail_half_need_clear", False))
                ):
                    continue
                events.append((int(t_hit), inst, float(ret), str(reason)))
            # Path-quality cuts: peak stalled <cap while red, or peak/mae too weak.
            # Walk 1m once per hour per leg; updates peak_ts/mae even if no fire.
            if (
                peak_stall_ms > 0
                or mae_dom_ratio_v > 0
                or adverse_vel_bars > 0
                or grind_exit_bars_v > 0
                or soft_grind_bars_v > 0
                or shallow_stuck_bars > 0
                or ct_shape_bars > 0
                or shallow_mae_thr_v > 0
                or soft_peak_mae_thr_v > 0
                or ake_fast_on
                or vh_exit_on
                or park2_exit_on
                or park4_exit_on
                or fade3_exit_on
                or act10_exit_on
                or wif_exit_on
                or aave_exit_on
                or pnut_exit_on
                or fart_exit_on
                or bera_exit_on
                or cap_exit_on
                or dood_exit_on
                or plat_exit_on
                or aixbt_exit_on
            ):
                for inst, leg in open_legs.items():
                    if int(getattr(leg, "_pq_hour", -1) or -1) == int(ts):
                        hit_pq = getattr(leg, "_pq_hit", None)
                    else:
                        hit_pq = _first_path_quality_cut(leg, int(ts), int(t_end))
                        try:
                            leg._pq_hour = int(ts)  # type: ignore[attr-defined]
                            leg._pq_hit = hit_pq  # type: ignore[attr-defined]
                        except Exception:
                            pass
                    if hit_pq is None:
                        continue
                    t_pq, ret_pq, reason_pq = hit_pq
                    if (
                        max(int(leg.entry_ts), int(ts))
                        <= int(t_pq)
                        < int(t_end)
                    ):
                        events.append(
                            (int(t_pq), inst, float(ret_pq), str(reason_pq))
                        )
            # Dead-leg: hold >= N min, peak never reached cap, mark still red.
            # Evaluate BEFORE relying on this-hour next_hit peak walk for the
            # due-ts open check: use peak as-of prior hours only for hour-open
            # rechecks; for mid-hour due, next_hit above already refreshed peak.
            if dead_leg_ms > 0:
                for inst, leg in open_legs.items():
                    if dead_leg_long_only_v and str(
                        getattr(leg, "side", "short") or "short"
                    ).lower() != "long":
                        continue
                    peak = float(getattr(leg, "peak_ret", 0.0) or 0.0)
                    if peak >= dead_leg_peak_cap_v - 1e-15:
                        continue
                    t_due = int(leg.entry_ts) + int(dead_leg_ms)
                    # If due lands on/after hour end, check last ms of prior hour
                    # so 60m-from-:00 still fires inside the entry hour.
                    t_fire = int(t_due)
                    if t_fire >= int(t_end):
                        t_fire = int(t_end) - 1
                    checks: list[int] = []
                    if max(int(leg.entry_ts), int(ts)) <= t_fire < int(t_end):
                        checks.append(int(t_fire))
                    elif int(t_due) <= int(ts) < int(t_end):
                        checks.append(int(ts))
                    for t_chk in checks:
                        px = fill_px(_real_inst(inst, leg), float(leg.o), int(t_chk))
                        if float(px or 0) <= 0:
                            continue
                        ret = float(_leg_px_ret(leg, float(px)))
                        if ret < -1e-8:
                            events.append((int(t_chk), inst, ret, "dead_leg"))
                            break
            # Due time-based trail confirms this hour (mark px, not trigger floor).
            if trail_confirm_ms > 0:
                for inst, leg in list(open_legs.items()):
                    c_ts = int(getattr(leg, "trail_confirm_ts", 0) or 0)
                    if c_ts <= 0:
                        continue
                    if c_ts < max(int(leg.entry_ts), ts) or c_ts >= t_end:
                        continue
                    events.append((int(c_ts), inst, 0.0, "trail_confirm"))
            events.sort(key=lambda x: x[0])
            next_exit = events[0][0] if events else None
            melt_check_ts = int(next_exit) if next_exit is not None else (
                int(polls[poll_i]) if poll_i < len(polls) else min(t_end - 1, ts + poll_ms)
            )
            if process_day_melt(melt_check_ts, day):
                break
            if process_peak_dd(melt_check_ts, day):
                break
            next_div = None
            if div_exit_thr_v > 0:
                while div_poll_i < len(polls) and int(polls[div_poll_i]) <= int(ts):
                    div_poll_i += 1
                if div_poll_i < len(polls):
                    next_div = int(polls[div_poll_i])
            free = max(0, max_slots - len(open_legs))
            can_fill = (not cool_blocked) and (not peak_dd_armed) and free > 0
            if can_fill:
                while poll_i < len(polls) and int(polls[poll_i]) < int(fill_ok_after):
                    poll_i += 1
                next_poll = polls[poll_i] if poll_i < len(polls) else None
            else:
                next_poll = None
            # Prefer earliest of (div check, fill poll) before TP/SL.
            if next_div is not None and (next_exit is None or next_div <= next_exit):
                if next_poll is None or next_div <= int(next_poll):
                    process_div_exit(int(next_div), day)
                    process_trail_through_floor(int(next_div), day)
                    if major_flat_poll_on:
                        maybe_flat_shorts_major_up(int(next_div), day)
                    if blew and float(topup_floor or 0.0) <= 0:
                        break
                    div_poll_i += 1
                    if (
                        can_fill
                        and next_poll is not None
                        and int(next_poll) == int(next_div)
                    ):
                        before = n_enter
                        do_fills(next_poll, mid=True)
                        n_poll_fill += max(0, n_enter - before)
                        poll_i += 1
                    continue
            if next_poll is not None and (next_exit is None or next_poll <= next_exit):
                process_div_exit(int(next_poll), day)
                process_trail_through_floor(int(next_poll), day)
                if major_flat_poll_on:
                    maybe_flat_shorts_major_up(int(next_poll), day)
                _try_trail_rejoins(int(next_poll), day)
                if blew and float(topup_floor or 0.0) <= 0:
                    break
                before = n_enter
                do_fills(next_poll, mid=True)
                n_poll_fill += max(0, n_enter - before)
                poll_i += 1
                if next_div is not None and int(next_div) == int(next_poll):
                    div_poll_i += 1
                continue
            if not events:
                break
            t_hit, inst, ret, reason = events[0]
            if inst not in open_legs:
                continue
            process_div_exit(int(t_hit), day)
            process_trail_through_floor(int(t_hit), day)
            if blew and float(topup_floor or 0.0) <= 0:
                break
            if inst not in open_legs:
                continue
            if str(reason) == "trail_confirm":
                leg = open_legs[inst]
                real_i = str(getattr(leg, "inst", "") or inst)
                if int(getattr(leg, "trail_confirm_ts", 0) or 0) != int(t_hit):
                    # stale / already cleared
                    continue
                px = fill_px(real_i, float(leg.o), int(t_hit), fetch=True)
                if px <= 0:
                    row = (maps.get(real_i) or {}).get(ts)
                    if row:
                        try:
                            px = float(row[1])
                        except Exception:
                            px = 0.0
                if px > 0 and _still_should_trail(leg, int(t_hit), float(px)):
                    open_legs.pop(inst, None)
                    _clear_trail_confirm(leg)
                    n_trail_confirm_flat += 1
                    # reason trail is price-slipped path; bake market adverse into px
                    side_tc = str(getattr(leg, "side", "short") or "short").lower()
                    px_f = float(px)
                    if float(slip) > 0:
                        if side_tc == "long":
                            px_f *= 1.0 - float(slip)
                        else:
                            px_f *= 1.0 + float(slip)
                    if close_leg(
                        leg,
                        _leg_px_ret(leg, float(px_f)),
                        "trail",
                        day,
                        hit_ts=int(t_hit),
                    ):
                        break
                else:
                    _clear_trail_confirm(leg)
                    n_trail_confirm_cancel += 1
                    continue
                process_day_melt(t_hit, day)
                process_peak_dd(t_hit, day)
                process_div_exit(int(t_hit), day)
                if refill_wait_ms > 0:
                    refill_at = int(t_hit) + refill_wait_ms
                    fill_ok_after = max(int(fill_ok_after), refill_at)
                    if refill_at < t_end and in_entry_window(refill_at, ts):
                        polls = sorted(set(polls + [refill_at]))
                        poll_i = next(
                            (i for i, p in enumerate(polls) if p >= refill_at),
                            len(polls),
                        )
                        div_poll_i = next(
                            (i for i, p in enumerate(polls) if p >= int(t_hit)),
                            len(polls),
                        )
                    elif refill_at >= t_end:
                        pending_polls.append(refill_at)
                continue
            leg = open_legs[inst]
            # trail_split_2 stage1: close half, keep leg + peak; no cool; may rejoin.
            if (
                trail_split_2_v
                and str(reason) == "trail"
                and not bool(getattr(leg, "trail_half_done", False))
                and float(leg.margin) >= MIN_MARGIN * 2
            ):
                closed_m = float(leg.margin) * 0.5
                _clear_trail_confirm(leg)
                if close_leg(
                    leg,
                    float(ret),
                    "trail_half",
                    day,
                    hit_ts=int(t_hit),
                    close_margin=closed_m,
                ):
                    open_legs.pop(inst, None)
                    break
                leg.margin = float(leg.margin) - closed_m
                leg.trail_parked_margin = closed_m
                leg.trail_half_done = True
                leg.trail_half_need_clear = True
                leg.trail_stage1_ts = int(t_hit)
                _arm_e, _gap_e, _eg_e = _eff_trail(int(t_hit))
                peak_now = float(getattr(leg, "peak_ret", 0.0) or 0.0)
                floor_now = max(0.0, peak_now - float(_eg_e))
                leg.trail_peak_snap = float(peak_now)
                leg.trail_floor_snap = float(floor_now)
                o0 = float(leg.o)
                side_h = str(getattr(leg, "side", "short") or "short").lower()
                if o0 > 0 and side_h == "long":
                    leg.trail_peak_px = o0 * (1.0 + peak_now)
                    leg.trail_floor_px = o0 * (1.0 + floor_now)
                elif o0 > 0:
                    leg.trail_peak_px = o0 * (1.0 - peak_now)
                    leg.trail_floor_px = o0 * (1.0 - floor_now)
                else:
                    leg.trail_peak_px = 0.0
                    leg.trail_floor_px = 0.0
                _clear_hit_cache_inst(_real_inst(inst, leg))
                process_day_melt(t_hit, day)
                process_peak_dd(t_hit, day)
                process_div_exit(int(t_hit), day)
                _try_trail_rejoins(int(t_hit), day)
                continue
            # stage2 or normal full exit (incl. trail after half — forfeit rejoin)
            open_legs.pop(inst, None)
            _clear_trail_confirm(leg)
            if str(reason) == "trail":
                leg.trail_parked_margin = 0.0
                leg.trail_half_done = False
                leg.trail_half_need_clear = False
                leg.trail_stage1_ts = 0
                leg.trail_peak_snap = 0.0
                leg.trail_floor_snap = 0.0
                leg.trail_peak_px = 0.0
                leg.trail_floor_px = 0.0
            if close_leg(leg, ret, reason, day, hit_ts=t_hit):
                break
            process_day_melt(t_hit, day)
            process_peak_dd(t_hit, day)
            process_div_exit(int(t_hit), day)
            _try_trail_rejoins(int(t_hit), day)
            if refill_wait_ms > 0:
                refill_at = int(t_hit) + refill_wait_ms
                fill_ok_after = max(int(fill_ok_after), refill_at)
                if refill_at < t_end and in_entry_window(refill_at, ts):
                    polls = sorted(set(polls + [refill_at]))
                    poll_i = next(
                        (i for i, p in enumerate(polls) if p >= refill_at), len(polls)
                    )
                    div_poll_i = next(
                        (i for i, p in enumerate(polls) if p >= int(t_hit)), len(polls)
                    )
                elif refill_at >= t_end:
                    pending_polls.append(refill_at)

        _update_trail_peaks(ts)
        process_trail_through_floor(int(ts) + bt.HOUR_MS - 1, day)
        _try_trail_rejoins(int(ts) + bt.HOUR_MS - 1, day)

        # Cross-day carry: after first BJ 1H fully walked, flatten legs whose
        # close is not better than that hour's open (only overnight-armed insts).
        if (
            flat_bj_carry_on
            and bj_carry_insts
            and int(bj_carry_hour_ts) == int(ts)
        ):
            hit_close = int(ts) + bt.HOUR_MS - 1
            n_closed_carry = 0
            for inst in list(bj_carry_insts):
                leg = open_legs.get(inst)
                if leg is None:
                    continue
                row = (maps.get(_real_inst(inst, leg)) or {}).get(int(ts))
                if not row:
                    continue
                try:
                    o_h = float(row[1])
                    c_h = float(row[4])
                except Exception:
                    continue
                if o_h <= 0 or c_h <= 0:
                    continue
                side = str(getattr(leg, "side", "short") or "short").lower()
                if flat_bj_carry_short_only_v and side == "long":
                    continue
                better = (c_h > o_h) if side == "long" else (c_h < o_h)
                if better:
                    continue
                px = float(c_h)
                open_legs.pop(inst, None)
                if close_leg(
                    leg,
                    _leg_px_ret(leg, px),
                    "bj_carry_1h_flat",
                    day,
                    hit_ts=int(hit_close),
                ):
                    n_closed_carry += 1
                    bj_carry_insts.clear()
                    bj_carry_hour_ts = 0
                    break
                n_closed_carry += 1
            if n_closed_carry > 0:
                n_bj_carry_1h_flat += 1
                n_bj_carry_1h_flat_legs += n_closed_carry
            bj_carry_insts.clear()
            bj_carry_hour_ts = 0

    # End-of-window: either force-flat, or keep open and mark MTM (unrealized in equity).
    end_ts = int(stamps[-1]) + bt.HOUR_MS - 1 if stamps else 0
    if t1 is not None and stamps:
        end_ts = min(int(end_ts), int(t1) - 1)
    n_eod = 0
    if open_legs and stamps and bool(eod_flat):
        ts = stamps[-1]
        day = _bj_day_str(int(ts))
        for inst, leg in list(open_legs.items()):
            real = _real_inst(inst, leg)
            px = fill_px(real, float(leg.o), int(end_ts), fetch=False)
            if px <= 0:
                row = (maps.get(real) or {}).get(ts)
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

    mtm_end_clamped = float(mtm_eq(int(end_ts), clamp_band=True)) if stamps else float(eq)
    # Hour-end report: 1H close mark, unclamped — comparable to live totalEq
    mtm_end = float(mtm_eq(int(end_ts), clamp_band=False)) if stamps else float(eq)
    # Day-window / no eod_flat: report MTM so open unrealized counts in equity.
    eq_report = mtm_end if (not bool(eod_flat) or open_legs) else float(eq)
    # After eod_flat, eq already includes realized; mtm_end == eq when flat.
    if bool(eod_flat):
        eq_report = float(eq)
    if risk_sleeve_frac_v > 0:
        # Wealth = trading sleeve + vault (vault has no open MTM).
        eq_report = float(eq_report) + float(vault)
        mtm_end = float(mtm_end) + float(vault)
        mtm_end_clamped = float(mtm_end_clamped) + float(vault)

    return {
        "equity0": eq0,
        "equity_end": round(eq_report, 2),
        "equity_end_realized": round(
            float(eq) + (float(vault) if risk_sleeve_frac_v > 0 else 0.0), 2
        ),
        "equity_end_trade": round(float(eq), 2),
        "vault_end": round(float(vault), 2),
        "risk_sleeve_frac": float(risk_sleeve_frac_v),
        "risk_sleeve_seed": float(risk_sleeve_seed_v),
        "n_risk_sleeve_bank": int(n_risk_sleeve_bank),
        "n_risk_sleeve_refill": int(n_risk_sleeve_refill),
        "equity_end_mtm": round(mtm_end, 2),
        "equity_end_mtm_clamped": round(mtm_end_clamped, 2),
        "mtm_mark": "1h_close_unclamped" if not bool(eod_flat) else "eod_flat",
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
        "entry_trace": entry_trace if entry_trace is not None else [],
        "open_legs_end": (
            [
                {
                    "inst": L.inst,
                    "side": str(getattr(L, "side", "short") or "short"),
                    "entry_ts": int(L.entry_ts),
                    "entry_px": round(float(L.o), 8),
                    "rank_ret": round(float(L.rank_ret), 6),
                    "margin": round(float(L.margin), 4),
                    "sz": round(float(getattr(L, "sz", 0) or 0), 4),
                    "peak_ret": round(float(getattr(L, "peak_ret", 0) or 0), 6),
                    "peak_ts": int(getattr(L, "peak_ts", 0) or 0),
                    "last_px": round(
                        float(fill_px(L.inst, float(L.o), int(end_ts))), 8
                    ),
                    "u_pnl": round(
                        float(L.margin)
                        * float(lever)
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
        "sl_cool_until_end": dict(sl_cool_until),
        "trail_cool_until_end": dict(trail_block_until),
        "fills_ok_after_ms_end": int(fill_ok_after or 0),
        "consec_sl_cool_until_end": int(consec_cool_until or 0),
        "day_regime_tight_end": bool(day_regime_tight),
        "hedge_flow_side_end": (
            str(last_hedge_flow_side) if last_hedge_flow_side else None
        ),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "stopped_min_eq": stopped_min_eq,
        "stopped_min_eq_day": stopped_min_eq_day,
        "stopped_max_dd": stopped_max_dd,
        "stopped_max_dd_day": stopped_max_dd_day,
        "stop_at_min_eq": stop_min_eq_on,
        "stop_at_max_dd": stop_dd_pct,
        "min_eq_stop": min_eq_stop,
        "n_enter": n_enter,
        "n_enter_dual_opp": int(n_enter_dual_opp),
        "entry_dual_opposite": bool(dual_opp_v),
        "n_exit": n_exit,
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_trail": n_trail,
        "n_trail_half": n_trail_half,
        "n_trail_rejoin": n_trail_rejoin,
        "trail_split_2": trail_split_2_v,
        "trail_confirm_sec": float(trail_confirm_ms) / 1000.0,
        "trail_confirm_1m": int(trail_confirm_1m_n),
        "n_trail_confirm_arm": n_trail_confirm_arm,
        "n_trail_confirm_flat": n_trail_confirm_flat,
        "n_trail_confirm_cancel": n_trail_confirm_cancel,
        "n_div_exit": n_div_exit,
        "n_div_exit_legs": n_div_exit_legs,
        "div_exit_thr": div_exit_thr_v,
        "div_exit_min_btc": div_exit_min_btc_v,
        "div_exit_min_hold_sec": float(div_exit_min_hold_sec or 0.0),
        "div_exit_keep_profit": div_exit_keep_profit_on,
        "n_skip_div_exit_profit": n_skip_div_exit_profit,
        "div_cool_h": float(div_cool_h or 0.0),
        "div_entry_thr": div_entry_thr_v,
        "div_entry_max_lead": div_entry_max_lead_v,
        "div_lookback_h": div_lookback_h_v,
        "day_pnl_regime": day_pnl_regime_on,
        "day_regime_anchor": day_regime_anchor_v,
        "day_regime_tight_block_entry": day_regime_tight_block_v,
        "div_keep_when_loose": div_keep_when_loose_v,
        "n_skip_regime_tight": int(n_skip_regime_tight),
        "day_green_trail_arm": day_green_trail_arm_v,
        "day_green_trail_gap": day_green_trail_gap_v,
        "day_regime_red_thr": day_regime_red_thr_v,
        "day_regime_recover_thr": day_regime_recover_thr_v,
        "n_skip_div_entry": n_skip_div_entry,
        "n_skip_div_chase": n_skip_div_chase,
        "majors_ref": "both",
        "band_ss_allow_short": bool(band_ss_short_on),
        "band_long_hard_only": bool(band_long_hard_only_on),
        "post_red_cool_ret": float(post_red_cool_v),
        "n_skip_post_red": int(n_skip_post_red),
        "n_maxhold": n_maxhold,
        "n_skip_cool": n_skip_cool,
        "n_skip_sl_cool": n_skip_sl_cool,
        "n_skip_tp_reentry": n_skip_tp_reentry,
        "n_skip_trail_cool": n_skip_trail_cool,
        "trail_arm": trail_arm_v,
        "trail_gap": trail_gap_v,
        "trail_min_dist": trail_min_dist_v,
        "trail_eff_gap": trail_eff_gap_v,
        "trail_sl_init": trail_sl_init_v,
        "trail_cool_h": float(trail_cool_h or 0),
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
        "daily_sl_flat": day_sl_flat_on,
        "n_skip_day_sl_cap": n_skip_day_sl_cap,
        "n_day_sl_cap": n_day_sl_cap,
        "n_day_sl_flat": n_day_sl_flat,
        "n_day_sl_flat_legs": n_day_sl_flat_legs,
        "daily_sl_soft_cap": soft_cap,
        "daily_sl_soft_mult": soft_mult if soft_cap > 0 else 0.0,
        "n_day_sl_soft": n_day_sl_soft,
        "n_enter_soft": n_enter_soft,
        "trend_on": trend_on,
        "trend_dir": trend_dir_on,
        "long_from_losers": long_from_losers_on,
        "short_still_worsening": short_worsen_on,
        "day_flow_mode": day_flow,
        "day_flow_btc_thr": day_flow_thr,
        "day_flow_btc_thr_short": day_flow_thr_short,
        "day_flow_btc_hard_thr": day_flow_hard_thr if day_flow.startswith("hedge_band_day_open") else 0.0,
        "hedge_band_state_end": hedge_band_state if day_flow.startswith("hedge_band_day_open") else "",
        "n_hedge_band_s1": n_hedge_band_s1,
        "n_hedge_band_s2": n_hedge_band_s2,
        "n_hedge_band_ss": n_hedge_band_ss,
        "n_hedge_band_revert": n_hedge_band_revert,
        "n_hedge_band_flat_short": n_hedge_band_flat_short,
        "n_hedge_band_flat_long": n_hedge_band_flat_long,
        "n_hedge_band_s1_from_low": n_hedge_band_s1_from_low,
        "day_flow_from_low_thr": day_flow_from_low,
        "band_wait_mode": bool(band_wait_mode),
        "allow_mid_refill": allow_mid,
        "bj01_rev_entry": bj01_rev_on,
        "bj01_entry_hours": list(bj01_hours),
        "bj01_wave_n": bj01_wave_n_v,
        "bj01_wave_frac": bj01_wave_frac_v,
        "bj01_invert_entry": bj01_invert_entry_v,
        "bj01_min_abs_ret": bj01_min_abs_v,
        "bj01_ticker_24h_min_abs": bj01_t24_min_abs_v,
        "n_skip_bj01_t24": n_skip_bj01_t24,
        "bj01_turn_thr": bj01_turn_thr_v,
        "n_enter_bj01": n_enter_bj01,
        "n_skip_bj01_hour": n_skip_bj01_hour,
        "n_skip_bj01_empty": n_skip_bj01_empty,
        "bj01_skip_h1_after_h0_long_div": bj01_skip_h1_h0_long_div_v,
        "n_skip_bj01_h1_h0div": n_skip_bj01_h1_h0div,
        "bj01_day_side_sticky": bj01_day_side_sticky_v,
        "n_bj01_sticky_use": n_bj01_sticky_use,
        "n_bj01_sticky_set": n_bj01_sticky_set,
        "n_bj01_sticky_clear": n_bj01_sticky_clear,
        "bj01_thin_skip_when_unreliable": bj01_thin_skip_when_unreliable_v,
        "n_bj01_thin_skip_unrel": n_bj01_thin_skip_unrel,
        "bj01_next_hour_cool_after_long_wash": bj01_next_hour_cool_after_long_wash_v,
        "n_skip_bj01_next_hour_cool": n_skip_bj01_next_hour_cool,
        "bj01_thin_mode": bj01_thin_mode_v or "",
        "bj01_pool_skip_blocked": bj01_pool_skip_blocked_v,
        "bj01_thin_vol_pct": bj01_thin_vol_pct_v if bj01_thin_mode_v else 0.0,
        "bj01_mild_ar": bj01_mild_ar_v if bj01_thin_mode_v else 0.0,
        "bj01_thin_size_mult": bj01_thin_size_mult_v if bj01_thin_mode_v == "size_thin" else 0.0,
        "n_skip_bj01_thin": n_skip_bj01_thin,
        "n_bug_bj01_thin": n_bug_bj01_thin,
        "bj01_pick_log": bj01_pick_log if bj01_log_picks_v else [],
        "n_bj01_thin_sized": n_bj01_thin_sized,
        "n_skip_day_flow": n_skip_day_flow,
        "n_enter_day_flow_long": n_enter_day_flow_long,
        "n_ma5_flip_flat": n_ma5_flip_flat,
        "n_ma5_flip_flat_legs": n_ma5_flip_flat_legs,
        "ma5_regime_end": ma5_regime,
        "n_skip_short_worsen": n_skip_short_worsen,
        "n_skip_prior_2h": n_skip_prior_2h,
        "entry_prior_2h_trend": prior_2h_trend_on,
        "max_board_pick_rank": max_board_pick_rank_n,
        "skip_short_prior1h_against": skip_short_prior1h_against_on,
        "long_require_rank_h": long_require_rank_h_v,
        "long_require_top_n": long_require_top_n_v if long_require_rank_h_v > 0 else 0,
        "n_skip_max_board_rank": n_skip_max_board_rank,
        "n_skip_prior1h_against": n_skip_prior1h_against,
        "n_skip_long_short_h": n_skip_long_short_h,
        "n_skip_btc_lag": n_skip_btc_lag,
        "entry_skip_prior1h_ext": prior1h_ext_v,
        "entry_skip_prior1h_ext_short_only": prior1h_ext_short_only_v,
        "n_skip_prior1h_ext": n_skip_prior1h_ext,
        "entry_btc_lag_skip": btc_lag_skip_thr,
        "entry_btc_lag_min": btc_lag_lookback_m,
        "entry_btc_lag_long_only": btc_lag_long_only_v,
        "hedge_flip_free_slots": hedge_flip_free_n,
        "n_hedge_flip_flat": n_hedge_flip_flat,
        "n_hedge_flip_flat_legs": n_hedge_flip_flat_legs,
        "hedge_flip_flat_all_losers": hedge_flip_flat_all_losers_on,
        "n_hedge_split_lock": n_hedge_split_lock,
        "n_hedge_split_flat_legs": n_hedge_split_flat_legs,
        "hedge_split_locked_side_end": hedge_split_locked_side,
        "board_rank_h": rank_h,
        "board_refresh": "1m" if refresh_1m else "hour",
        "peak_dd_frac": peak_dd_f,
        "peak_dd_flat": peak_dd_flat_on if peak_dd_f > 0 else False,
        "n_peak_dd": n_peak_dd,
        "n_skip_peak_dd": n_skip_peak_dd,
        "n_peak_dd_flat_legs": n_peak_dd_flat_legs,
        "n_peak_dd_ratchet": n_peak_dd_ratchet,
        "profit_lock_frac": profit_lock_f,
        "n_profit_lock": n_profit_lock,
        "n_skip_profit_lock": n_skip_profit_lock,
        "n_profit_lock_unlock": n_profit_lock_unlock,
        "tp_pullback_ladder": list(tp_ladder) if tp_ladder_on else [],
        "board_displace_filter": displace_on,
        "min_list_age_days": min_age_days,
        "n_skip_young": n_skip_young,
        "exit_slip": float(slip),
        "exit_mode": "limit" if float(slip) <= 0 else "market_slip",
        "sl_book_margin": float(book_sl_m),
        "require_top_n_all_abs": require_top_all,
        "trend_range_side_cap": int(range_side_cap) if range_side_cap > 0 else max(1, int(max_slots) // 2),
        "trend_flip_flat": flip_flat_on,
        "trend_bull_mode": bull_mode,
        "trend_range_mode": range_mode,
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
        "n_skip_dd6": n_skip_dd6,
        "n_enter_trend_half": n_enter_trend_half,
        "n_enter_long": n_enter_long,
        "n_enter_by_regime": dict(n_enter_by_regime),
        "n_hours_by_regime": dict(n_hours_by_regime),
        "tp_reentry": tp_mode,
        "tp_cool_h": float(tp_cool_h),
        "tp_pullback_pct": float(tp_pb),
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
        "flat_short_on_major_up": flat_short_major_on,
        "major_flat_min_btc": major_flat_min_btc_v,
        "n_skip_major_flat_btc": n_skip_major_flat_btc,
        "major_flat_short_cool_h": major_flat_short_cool_h_v,
        "short_sl_dump_cool_h": short_sl_dump_cool_h_v,
        "short_sl_board_cool_bj_day": short_sl_board_cool_bj_day_on,
        "n_short_sl_dump_cool": n_short_sl_dump_cool,
        "bj_flat_loss_short_cool_h": bj_flat_loss_short_cool_h_v,
        "n_bj_flat_loss_short_cool": n_bj_flat_loss_short_cool,
        "n_skip_major_flat_cool": n_skip_major_flat_cool,
        "major_up_sticky_day": major_sticky_on,
        "major_reclaim_day_open": major_reclaim_on,
        "major_up_flip_long": major_flip_long_on,
        "major_up_policy": major_up_pol.kind,
        "major_up_short_gainers": major_up_pol.kind == "ugs",
        "major_up_long_gainers": major_up_pol.kind == "ugl",
        "major_up_long_losers": major_up_pol.kind == "ull",
        "major_up_thr_no_entry": major_up_thr_no_entry_on,
        "n_enter_ugs": n_enter_ugs,
        "n_enter_ugl": n_enter_ugl,
        "n_enter_ull": n_enter_ull,
        "n_enter_uls": n_enter_uls,
        "n_skip_thr_no_entry": n_skip_thr_no_entry,
        "major_flip_long_min_btc": major_flip_long_min_btc_v,
        "n_skip_flip_long_btc": n_skip_flip_long_btc,
        "n_skip_flip_long_nochase": n_skip_flip_long_nochase,
        "n_skip_prior_rally": n_skip_prior_rally,
        "n_skip_div_reentry": n_skip_div_reentry,
        "major_reclaim_lost_flat_long": major_reclaim_lost_flat_on,
        "major_reclaim_lost_mode": major_reclaim_lost_mode_v,
        "major_peak_fade_flat_long": major_peak_fade_on,
        "major_peak_fade_arm": major_peak_fade_arm_v,
        "major_peak_fade_gap": major_peak_fade_gap_v,
        "major_peak_fade_mode": major_peak_fade_mode_v,
        "major_peak_fade_force_short": major_peak_fade_force_short_v,
        "major_reclaim_hold_h": major_reclaim_hold_h_v,
        "n_enter_major_long": n_enter_major_long,
        "n_skip_major_sticky": n_skip_major_sticky,
        "n_major_reclaim_lost_flat": n_major_reclaim_lost_flat,
        "n_major_reclaim_lost_flat_legs": n_major_reclaim_lost_flat_legs,
        "n_major_peak_fade_flat": n_major_peak_fade_flat,
        "n_major_peak_fade_flat_legs": n_major_peak_fade_flat_legs,
        "n_skip_major_fade_short": n_skip_major_fade_short,
        "n_skip_reclaim_hold": n_skip_reclaim_hold,
        "flat_shorts_bj_open": flat_shorts_bj_on,
        "flat_all_bj_open": flat_all_bj_on,
        "flat_loss_bj_open": flat_loss_bj_on,
        "flat_bj_carry_1h": flat_bj_carry_on,
        "flat_bj_carry_short_only": bool(
            flat_bj_carry_short_only_v and flat_bj_carry_on
        ),
        "n_major_flat": n_major_flat,
        "n_major_flat_legs": n_major_flat_legs,
        "n_major_flat_soft": n_major_flat_soft,
        "n_major_flat_soft_legs": n_major_flat_soft_legs,
        "n_freeze_long_sl_cool": n_freeze_long_sl_cool,
        "flat_short_bounce_guard": bounce_guard_on,
        "bounce_guard_btc_min": bounce_btc_min,
        "bounce_guard_need_hl": bounce_need_hl,
        "bounce_guard_loss_frac": bounce_loss_frac,
        "bounce_guard_or_open24_improve": bounce_or_o24,
        "bounce_guard_min_avg_loss": bounce_min_avg_loss,
        "bounce_guard_sticky": bounce_sticky_on,
        "n_bounce_flat": n_bounce_flat,
        "n_bounce_flat_legs": n_bounce_flat_legs,
        "n_skip_bounce_guard": n_skip_bounce_guard,
        "block_short_before_bj_hour": block_short_before_h,
        "n_skip_bj_morning": n_skip_bj_morning,
        "n_skip_btc_day": n_skip_btc_day,
        "n_skip_btc_h1": n_skip_btc_h1,
        "skip_short_btc_day_ret": skip_btc_day_v,
        "skip_short_after_btc_h1_thr": skip_btc_h1_thr_v,
        "n_bj_open_flat": n_bj_open_flat,
        "n_bj_open_flat_legs": n_bj_open_flat_legs,
        "n_bj_open_flat_loss": n_bj_open_flat_loss,
        "n_bj_open_flat_loss_legs": n_bj_open_flat_loss_legs,
        "n_bj_carry_1h_flat": n_bj_carry_1h_flat,
        "n_bj_carry_1h_flat_legs": n_bj_carry_1h_flat_legs,
        "major_up_ref": major_ref,
        "max_bounce_from_low24": max_bounce,
        "n_skip_bounce": n_skip_bounce,
        "skip_if_up_move_24h": up24_thr,
        "n_skip_up24": n_skip_up24,
        "skip_if_down_move_24h": down24_thr,
        "n_skip_down24": n_skip_down24,
        "pnl_long": round(pnl_long_sum, 2),
        "pnl_short": round(pnl_short_sum, 2),
        "n_exit_long": n_exit_long,
        "n_exit_short": n_exit_short,
        "n_tp_long": n_tp_long,
        "n_sl_long": n_sl_long,
        "n_tp_short": n_tp_short,
        "n_sl_short": n_sl_short,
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
        "sl_cool_bj_day": sl_cool_bj_day_on,
        "inst_stats": inst_stats,
        "win_exit_pct": round(wins / max(n_exit, 1) * 100.0, 1),
        "max_slots": max_slots,
        "tp": tp,
        "sl": sl,
        "max_hold_h": max_hold_h,
        "dead_leg_min": dead_leg_min_v,
        "dead_leg_peak_cap": dead_leg_peak_cap_v,
        "n_dead_leg": n_dead_leg,
        "peak_stall_min": peak_stall_min_v,
        "peak_stall_cap": peak_stall_cap_v,
        "n_peak_stall": n_peak_stall,
        "mae_dom_ratio": mae_dom_ratio_v,
        "mae_dom_min_hold_min": float(mae_dom_min_hold_ms) / 60_000.0,
        "n_mae_dom": n_mae_dom,
        "shallow_mae_thr": shallow_mae_thr_v,
        "shallow_mae_peak_cap": shallow_mae_peak_cap_v,
        "shallow_mae_long_only": shallow_mae_long_only_v,
        "n_shallow_mae": n_shallow_mae,
        "soft_peak_mae_thr": soft_peak_mae_thr_v,
        "soft_peak_mae_lo": soft_peak_mae_lo_v,
        "soft_peak_mae_hi": soft_peak_mae_hi_v,
        "soft_peak_mae_long_only": soft_peak_mae_long_only_v,
        "n_soft_peak_mae": n_soft_peak_mae,
        "n_ake_fast": n_ake_fast,
        "adverse_vel_min": float(adverse_vel_bars),
        "adverse_vel_thr": adverse_vel_thr_v,
        "n_adverse_vel": n_adverse_vel,
        "grind_exit_bars": grind_exit_bars_v,
        "grind_exit_long_only": grind_exit_long_only_v,
        "n_grind_exit": n_grind_exit,
        "soft_grind_bars": soft_grind_bars_v,
        "soft_grind_min_down": soft_grind_min_down_v,
        "soft_grind_net": soft_grind_net_v,
        "soft_grind_long_only": soft_grind_long_only_v,
        "n_soft_grind": n_soft_grind,
        "shallow_stuck_min": float(shallow_stuck_bars),
        "shallow_stuck_peak_cap": shallow_stuck_peak_cap_v,
        "shallow_stuck_rc": shallow_stuck_rc_v,
        "shallow_stuck_long_only": shallow_stuck_long_only_v,
        "n_shallow_stuck": n_shallow_stuck,
        "ct_shape_min": float(ct_shape_bars),
        "ct_shape_peak_cap": ct_shape_peak_cap_v,
        "ct_shape_stuck_rc": ct_shape_stuck_rc_v,
        "ct_shape_close_rc": ct_shape_close_rc_v,
        "ct_shape_min_mae": ct_shape_min_mae_v,
        "ct_shape_win_down": ct_shape_win_down_v,
        "ct_shape_win_net": ct_shape_win_net_v,
        "ct_shape_net_last": ct_shape_net_last_v,
        "ct_shape_max_mae_gap": ct_shape_max_mae_gap_v,
        "ct_shape_min_depth": ct_shape_min_depth_v,
        "ct_shape_max_bounce": ct_shape_max_bounce_v,
        "ct_shape_max_hold_min": (
            float(ct_shape_max_hold_ms) / 60_000.0 if ct_shape_max_hold_ms > 0 else 0.0
        ),
        "ct_shape_min_hold_min": (
            float(ct_shape_min_hold_ms) / 60_000.0 if ct_shape_min_hold_ms > 0 else 0.0
        ),
        "ct_shape_min_peak": ct_shape_min_peak_v,
        "ct_shape_no_touch": ct_shape_no_touch_v,
        "ct_shape_long_only": ct_shape_long_only_v,
        "n_ct_shape": n_ct_shape,
        "n_vh_exit": n_vh_exit,
        "n_park2_exit": n_park2_exit,
        "n_park4_exit": n_park4_exit,
        "n_fade3_exit": n_fade3_exit,
        "n_act10_exit": n_act10_exit,
        "n_wif_exit": n_wif_exit,
        "n_aave_exit": n_aave_exit,
        "n_pnut_exit": n_pnut_exit,
        "n_fart_exit": n_fart_exit,
        "n_bera_exit": n_bera_exit,
        "n_cap_exit": n_cap_exit,
        "n_dood_exit": n_dood_exit,
        "n_plat_exit": n_plat_exit,
        "n_aixbt_exit": n_aixbt_exit,
        "act10_exit": act10_exit_on,
        "wif_exit": wif_exit_on,
        "aave_exit": aave_exit_on,
        "pnut_exit": pnut_exit_on,
        "fart_exit": fart_exit_on,
        "bera_exit": bera_exit_on,
        "cap_exit": cap_exit_on,
        "dood_exit": dood_exit_on,
        "plat_exit": plat_exit_on,
        "aixbt_exit": aixbt_exit_on,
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
        f"6-slot anytime | fixedTP={'off' if not fixed_tp_on(TP) else f'{int(TP*100)}%'} "
        f"SL{int(SL*100)}% hold_default≤{MAX_HOLD_H}H (0=disabled) | "
        f"insts={len(panel)} deny={len(deny)} hours={len(stamps)}",
        flush=True,
    )

    windows = [("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365)]
    report = {
        "lookahead": False,
        "rule": {
            "rank": "open-Nh every 1H",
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
