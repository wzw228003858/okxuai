#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dump A oldpath jan24 trades (keep_trades). ac24fill had no blotter — current-engine replay."""
from __future__ import annotations

import csv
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
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = "100"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
EQ0 = 500.0
FOCUS = ("2024-01-08",)

OV = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_regime_tight_block_entry": True,
    "flat_loss_bj_open": True,
    "majors_ref": "both",
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
}


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def main() -> int:
    soft = 0.01
    # Single peak day (ac24fill ent=42); full-month too slow vs feb24 fill.
    t0, t1 = _ms("2024-01-08"), _ms("2024-01-09")
    last_ms = t1 - bt.HOUR_MS
    rec = json.loads((ROOT / "runs" / "recommend_F_flip05_trail.json").read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)
    stack.setdefault("max_abs_ret", float(gates.get("max_abs_ret") or 0.0))
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") or 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(stack.get("max_abs_ret") or 0.0),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last_ms]
    print(f"stamps={len(stamps)}", flush=True)
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    daily_path = FLOW / "_tmp_A_oldpath_jan24_trades_replay_daily.csv"
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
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
        day_flow_btc_thr=float(soft),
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
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=None,
        force_entry_short=False,
        daily_path=daily_path,
        daily_print_tag="A_oldpath/jan24_trades",
        keep_trades=True,
    )
    kw.update(OV)
    print("simulating…", flush=True)
    r = a6.simulate_6slot(**kw)
    trades = list(r.get("trades") or [])
    eq = float(r.get("equity_end") or 0)
    print(f"eq={eq:.1f} trades={len(trades)} enter={r.get('n_enter')}", flush=True)

    out_csv = FLOW / "F_A_oldpath_jan24_trades_replay.csv"
    fields = [
        "day", "inst", "side", "entry_bj", "exit_bj", "reason", "hold_h",
        "entry_px", "px_ret", "pnl", "margin", "eq_after", "entry_ts", "exit_ts",
    ]
    rows = []
    for t in trades:
        rows.append({
            "day": t.get("day"),
            "inst": t.get("inst"),
            "side": t.get("side"),
            "entry_bj": _fmt(int(t["entry_ts"])),
            "exit_bj": _fmt(int(t["exit_ts"])),
            "reason": t.get("reason"),
            "hold_h": t.get("hold_h"),
            "entry_px": t.get("entry_px"),
            "px_ret": t.get("px_ret"),
            "pnl": t.get("pnl"),
            "margin": t.get("margin"),
            "eq_after": t.get("eq_after"),
            "entry_ts": t.get("entry_ts"),
            "exit_ts": t.get("exit_ts"),
        })
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    focus_txt = FLOW / "F_A_oldpath_jan24_trades_replay_focus.txt"
    lines = [
        "NOTE: ac24fill 未存逐笔；此为当前引擎重放。",
        "ac24fill 日表: 1/3 ent=13 trail=13; 1/8 ent=42 trail=34; 1/23 ent=32 trail=27",
        f"replay eq={eq:.1f} enter={r.get('n_enter')} closed_trades={len(trades)}",
        "",
    ]
    for day in FOCUS:
        day_rows = [x for x in rows if x["day"] == day]
        lines.append(f"===== {day} n={len(day_rows)} =====")
        for x in day_rows:
            lines.append(
                f"{x['entry_bj']} -> {x['exit_bj']}  {x['side']:5} {x['inst']:<22} "
                f"{x['reason']:<14} hold={x['hold_h']} pnl={float(x['pnl']):+.2f} eq={float(x['eq_after']):.1f}"
            )
        lines.append("")
    focus_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {out_csv}", flush=True)
    print(f"wrote {focus_txt}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
