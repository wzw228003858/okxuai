#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Quick: on high-SL days, does the same inst SL more than once? (1H path, no intrabar)."""
from __future__ import annotations

import gc
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))


def ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def main() -> int:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    t0, t1 = ms("2025-09-01"), ms("2025-09-18") - bt.HOUR_MS
    print("loading…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - bt.DAY_MS, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= t1]
    print(f"hours={len(stamps)} (1H only, no intrabar)", flush=True)

    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=0.10,
        lever=float(bt.LEVER),
        max_slots=16,
        max_hold_h=0,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=None,
        eq0=500.0,
        consec_sl_cap=0,
        consec_sl_cool_h=0.0,
        consec_sl_flat=False,
        daily_loss_frac=0.0,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_cap=0,
        skip_major_up=0.0,
        major_up_ref="day_open",
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=0.005,
        day_flow_btc_hard_thr=0.0,
        hedge_flip_free_slots=8,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=0.10,
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.10 * float(bt.LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.015,
        majors_ref="both",
        keep_trades=True,
        daily_print_tag="probe_sl1h",
    )
    trades = r.get("trades") or []
    print(f"trades={len(trades)} n_sl={r.get('n_sl')} n_skip_cool={r.get('n_skip_cool')}", flush=True)
    if trades:
        print("keys", list(trades[0].keys()), flush=True)

    sl_by_day: dict[str, list[str]] = defaultdict(list)
    for t in trades:
        if str(t.get("reason") or "") != "sl":
            continue
        day = t.get("day")
        if not day and t.get("exit_ts"):
            day = datetime.fromtimestamp(int(t["exit_ts"]) / 1000, tz=BJ).strftime("%Y-%m-%d")
        inst = str(t.get("inst") or "")
        if day and inst:
            sl_by_day[str(day)].append(inst)

    ranked = sorted(sl_by_day.items(), key=lambda kv: -len(kv[1]))
    print("\n=== SL days (hedge_a3g05-like, 1H approx) ===", flush=True)
    n_days_multi = 0
    n_sl_from_multi = 0
    for day, insts in ranked:
        c = Counter(insts)
        multi = {k: v for k, v in c.items() if v >= 2}
        if multi:
            n_days_multi += 1
            n_sl_from_multi += sum(multi.values())
        if len(insts) >= 2 or multi:
            top = dict(sorted(multi.items(), key=lambda x: -x[1])[:6])
            print(
                f"{day} sl={len(insts)} uniq={len(c)} repeat_insts={len(multi)} {top}",
                flush=True,
            )

    tot_sl = sum(len(v) for v in sl_by_day.values())
    print(
        f"\nsummary: days_with_SL={len(sl_by_day)} days_with_same_inst_multi_SL={n_days_multi} "
        f"SL_total={tot_sl} SL_on_repeat_insts={n_sl_from_multi}",
        flush=True,
    )
    # also overall inst_stats top SL
    ist = r.get("inst_stats") or {}
    top_sl = sorted(
        ((k, int(v.get("n_sl") or 0)) for k, v in ist.items()),
        key=lambda x: -x[1],
    )[:15]
    print("top inst by n_sl (whole window):", top_sl, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
