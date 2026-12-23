#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aug26 A/C equity with majors day_open ret from **1m** (board still 1H)."""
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
os.environ.setdefault("BT_INTRA_MAX_MEM", "1200")
os.environ.setdefault("BT_INTRA_MAX_FILES", "32")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = float(bt.LEVER)
MIN_EQ = 100.0
FLOW = ROOT / "runs" / "bt_flows"
LABEL, START, END = "aug26", "2026-08-01", "2026-09-01"
EQ_1H_A = 371.34
EQ_1H_C = 423.44

BASE_A = {
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
}
BASE_C = {
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
}


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _ts(r) -> int:
    return int(float(r[0]))


def _load_majors_1m(start_ms: int, end_ms: int) -> dict:
    """inst → {ts: ohlcv}; HTTP fill if local window thin."""
    out: dict = {}
    for inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP"):
        rows = load_stored_candles(inst, "1m") or []
        win = [r for r in rows if start_ms <= _ts(r) < end_ms]
        expect = (end_ms - start_ms) // 60_000
        print(f"{inst} 1m win={len(win)}/{expect}", flush=True)
        if len(win) < expect * 0.98:
            print(f"  HTTP fill {inst} 1m...", flush=True)
            fetched = fetch_history_candles(
                inst, "1m", after_ms=start_ms - 60_000, before_ms=end_ms, pause=0.08
            )
            merged = merge_by_ts(rows, fetched)
            if len(merged) != len(rows):
                save_stored_candles(inst, "1m", merged)
            win = [r for r in merged if start_ms <= _ts(r) < end_ms]
            print(f"  after={len(win)}", flush=True)
        if len(win) < expect * 0.95:
            raise SystemExit(f"ABORT {inst} 1m incomplete {len(win)}/{expect}")
        m: dict[int, list] = {}
        for r in win:
            m[_ts(r)] = list(r)
        out[inst] = m
    return out


def _run(tag, soft, overlay, maps, stamps, ib, stack, majors_1m) -> dict:
    daily = FLOW / f"F_flip05_sl10_oldpath_1mmajors_{tag}_{LABEL}_daily.csv"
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
        day_flow_btc_thr=soft,
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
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
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=majors_1m,
        majors_maps_bar_ms=60_000,
        force_entry_short=False,
        daily_path=daily,
        daily_print_tag=f"{tag}/{LABEL}/1mmajors",
        keep_trades=False,
    )
    kw.update(overlay)
    print(f"simulate {tag}/{LABEL} majors=1m...", flush=True)
    r = a6.simulate_6slot(**kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    eq = float(r.get("equity_end") or 0)
    return {
        "key": f"{tag}/{LABEL}",
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_sl_short": int(r.get("n_sl_short") or 0),
        "max_dd": float(r.get("max_dd") or r.get("dd") or 0) or None,
        "daily_path": str(daily),
        "majors_bar": "1m",
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    rec = json.loads(
        (ROOT / "runs" / "recommend_F_flip05_trail.json").read_text(encoding="utf-8")
    )
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))

    t0 = _ms(START)
    last = _ms(END) - bt.HOUR_MS
    majors_1m = _load_majors_1m(t0, _ms(END))

    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = MIN_EQ
    print("loading 1H panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    print(f"stamps={len(stamps)}", flush=True)
    if len(stamps) < 24:
        print("ABORT too_few", flush=True)
        return 2
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=2)
    ib.drop_cache_daily = False

    a = _run("a5g05_cs2_mfb10", 0.01, BASE_A, maps, stamps, ib, stack, majors_1m)
    a["eq_1H_majors"] = EQ_1H_A
    a["delta_vs_1H"] = round(a["equity_end"] - EQ_1H_A, 2)
    c = _run("t03_a7g15", 0.003, BASE_C, maps, stamps, ib, stack, majors_1m)
    c["eq_1H_majors"] = EQ_1H_C
    c["delta_vs_1H"] = round(c["equity_end"] - EQ_1H_C, 2)

    out = {
        "label": LABEL,
        "parity": "compound eq*0.95/8 | IntraBar offline=False | oldpath | majors day_open from 1m",
        "A": a,
        "C": c,
    }
    path = FLOW / "F_flip05_sl10_oldpath_aug26_1mmajors_check.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("RESULT", json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    print(
        f"A aug26 1m-majors eq={a['equity_end']:.1f} "
        f"(1H-majors {EQ_1H_A:.1f}) Δ={a['delta_vs_1H']:+.1f} "
        f"enter={a['n_enter']} long={a['n_enter_long']}",
        flush=True,
    )
    print(
        f"C aug26 1m-majors eq={c['equity_end']:.1f} "
        f"(1H-majors {EQ_1H_C:.1f}) Δ={c['delta_vs_1H']:+.1f} "
        f"enter={c['n_enter']} long={c['n_enter_long']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
