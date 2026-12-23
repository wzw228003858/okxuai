#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Retest A a5g05_cs2_mfb10 jul26 (oldpath); compare ledger 594.2."""
from __future__ import annotations

import gc
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = float(bt.LEVER)
MIN_EQ = 100.0
FLOW = ROOT / "runs" / "bt_flows"
OLD_EQ = 594.2
LABEL, START, END = "jul26", "2026-07-01", "2026-08-01"


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def main() -> int:
    rows = load_stored_candles("BTC-USDT-SWAP", "1H") or []
    jul = [
        r
        for r in rows
        if datetime.fromtimestamp(int(float(r[0])) / 1000, BJ).strftime("%Y-%m")
        == "2026-07"
    ]
    print(f"BTC 1H n={len(rows)} jul26={len(jul)}", flush=True)
    if len(jul) < 600:
        print("ABORT: BTC jul26 incomplete", flush=True)
        return 2

    rec = json.loads((ROOT / "runs" / "recommend_F_flip05_trail.json").read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))

    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = MIN_EQ
    print("loading panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    t0 = _ms(START)
    last = _ms(END) - bt.HOUR_MS
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    print(f"stamps={len(stamps)}", flush=True)
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=2)
    ib.drop_cache_daily = False
    daily = FLOW / f"F_flip05_sl10_oldpath_check_a5g05_cs2_mfb10_{LABEL}_daily.csv"
    soft = 0.01
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=0.10,
        lever=LEVER,
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=2,
        consec_sl_cool_h=1.0,
        consec_sl_flat=True,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        major_flat_min_btc=0.01,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=soft,
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.05,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(stack.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.10 * LEVER,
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
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=soft,
        day_regime_recover_thr=0.005,
        majors_ref="both",
        force_entry_short=False,
        daily_path=daily,
        daily_print_tag=f"a5g05_cs2_mfb10/{LABEL}",
        keep_trades=False,
    )
    print("simulate jul26 oldpath...", flush=True)
    r = a6.simulate_6slot(**kw)
    eq = float(r.get("equity_end") or 0)
    out = {
        "key": f"a5g05_cs2_mfb10/{LABEL}",
        "equity_end": round(eq, 4),
        "old_ledger": OLD_EQ,
        "delta": round(eq - OLD_EQ, 4),
        "match": abs(eq - OLD_EQ) < 0.15,
        "n_enter": int(r.get("n_enter") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_sl_short": int(r.get("n_sl_short") or 0),
        "n_skip_regime_tight": int(r.get("n_skip_regime_tight") or 0),
        "daily_path": str(daily),
        "parity": "compound eq*0.95/8 | IntraBar offline=False | oldpath flip (long≈0) | BT_SKIP_UNIVERSE_SYNC",
        "engine_note": "oldpath_jul26_retest",
    }
    path = FLOW / "F_flip05_sl10_oldpath_jul26_check.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("RESULT", json.dumps(out, ensure_ascii=False), flush=True)
    print(
        f"MATCH={out['match']} new={eq:.2f} old={OLD_EQ:.2f} "
        f"delta={eq - OLD_EQ:+.2f} long={out['n_enter_long']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
