#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jan26 slday keep_trades drill: 1/18, 1/21, 1/26 reason breakdown."""
from __future__ import annotations

import gc
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_INTRA_CASCADE"] = "1m"

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))


def ms(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def pnl_of(t: dict) -> float:
    pnl = float(t.get("pnl") or 0)
    if pnl == 0 and t.get("px_ret") is not None and t.get("margin") is not None:
        pnl = float(t["px_ret"]) * float(t["margin"])
    return pnl


def main() -> None:
    keep, last = ms("2026-01-01"), ms("2026-02-01") - bt.HOUR_MS
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = 100
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep <= t <= last]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep, http_workers=2)
    soft = 0.01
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
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=500.0,
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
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
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=0.005,
        majors_ref="both",
        keep_trades=True,
    )
    trades = r.get("trades") or []
    print(f"eq={r.get('equity_end')} n={len(trades)} long={r.get('n_enter_long')}")

    # month reason rollup
    by_r: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        k = f"{t.get('side')}/{t.get('reason')}"
        by_r[k]["n"] += 1
        by_r[k]["pnl"] += pnl_of(t)
    print("\n===== MONTH reasons =====")
    for k, v in sorted(by_r.items(), key=lambda x: x[1]["pnl"]):
        print(f"  {k:28} n={v['n']:3d} pnl={v['pnl']:+.1f}")

    focus = {"2026-01-18", "2026-01-21", "2026-01-26", "2026-01-07"}
    for day in sorted(focus):
        print(f"\n===== {day} =====")
        day_r: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
        rows = []
        for t in trades:
            et = t.get("entry_ts")
            xt = t.get("exit_ts")
            ed = datetime.fromtimestamp(int(et) / 1000, BJ).strftime("%Y-%m-%d") if et else ""
            xd = datetime.fromtimestamp(int(xt) / 1000, BJ).strftime("%Y-%m-%d") if xt else ""
            if ed != day and xd != day:
                continue
            rows.append(t)
            k = f"{t.get('side')}/{t.get('reason')}"
            day_r[k]["n"] += 1
            day_r[k]["pnl"] += pnl_of(t)
        rows.sort(key=lambda t: int(t.get("exit_ts") or t.get("entry_ts") or 0))
        for k, v in sorted(day_r.items(), key=lambda x: x[1]["pnl"]):
            print(f"  {k:28} n={v['n']} pnl={v['pnl']:+.1f}")
        # print worst 8 exits
        worst = sorted(rows, key=lambda t: pnl_of(t))[:8]
        for t in worst:
            et = datetime.fromtimestamp(int(t["entry_ts"]) / 1000, BJ).strftime("%m-%d %H:%M")
            xt = datetime.fromtimestamp(int(t["exit_ts"]) / 1000, BJ).strftime("%H:%M") if t.get("exit_ts") else "?"
            print(
                f"    {et}->{xt} {str(t.get('inst')):22} {t.get('side')} {t.get('reason'):20} "
                f"pnl={pnl_of(t):+.1f}"
            )

    try:
        ib.drop_cache()
    except Exception:
        pass


if __name__ == "__main__":
    main()
