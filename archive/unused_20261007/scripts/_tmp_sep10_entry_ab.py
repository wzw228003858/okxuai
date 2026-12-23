#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/B: why Sep10 entry count differs — iso empty vs year-path after BJ flat."""
from __future__ import annotations

import gc
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ["BT_INTRA_CASCADE"] = "1m"

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
import retest_live_8slot_hold18_last1y as h18
import retest_live_onboard_offboard as ob
from bt_intrabar import IntraBarResolver

BJ = timezone(timedelta(hours=8))
REC = ROOT / "runs" / "recommend_F_flip05_trail.json"


def ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def bj(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, BJ).strftime("%m-%d %H:%M:%S")


def load_maps():
    rec = json.loads(REC.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    bt.GATES.update(
        min_disp=float(gates.get("min_disp") or 0.08),
        min_vol=float(gates.get("min_vol") or 10e6),
        min_abs_ret=float(gates.get("min_abs_ret") or 0.05),
        max_abs_ret=float(gates.get("max_abs_ret") or 0.0),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    keep_ms = ms("2025-09-01") - bt.DAY_MS
    last_ms = ms("2025-09-11")
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    return maps, stamps_all, ib, stack, gates


def sim(maps, stamps, ib, stack, gates, *, eq0: float, label: str, daily_reset: bool):
    sl_v = 0.10
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=5.0,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=float(eq0),
        consec_sl_cap=0,
        consec_sl_cool_h=0.0,
        consec_sl_flat=False,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_cap=1,
        skip_major_up=0.0,
        flat_short_on_major_up=False,
        major_up_sticky_day=False,
        major_reclaim_day_open=False,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=0.005,
        hedge_flip_free_slots=4,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(gates.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=sl_v * 5.0,
        allow_mid_refill=True,
        flat_all_bj_open=True,
        daily_reset_cool=bool(daily_reset),
        keep_trades=True,
        daily_print_tag=label,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return r


def sep10_entries(trades):
    sep10 = ms("2025-09-10")
    sep11 = ms("2025-09-11")
    rows = []
    for tr in trades or []:
        ets = int(tr.get("entry_ts") or 0)
        if sep10 <= ets < sep11:
            rows.append(tr)
    rows.sort(key=lambda t: (int(t["entry_ts"]), str(t.get("inst"))))
    return rows


def summarize(label, r, entries):
    by_h = Counter()
    by_side = Counter()
    for tr in entries:
        h = datetime.fromtimestamp(int(tr["entry_ts"]) / 1000, BJ).strftime("%H")
        by_h[h] += 1
        by_side[str(tr.get("side") or "?")] += 1
    skips = {
        k: r.get(k)
        for k in (
            "n_skip_trail_cool",
            "n_skip_sl_cool",
            "n_skip_displace",
            "n_skip_vol",
            "n_skip_day_sl_cap",
            "n_skip_day_melt",
            "n_hedge_flip_flat",
            "n_hedge_flip_flat_legs",
            "n_bj_open_flat",
            "n_bj_open_flat_legs",
            "n_enter",
            "n_trail",
            "n_sl",
        )
        if r.get(k) is not None
    }
    # day pnl from daily_log
    day = None
    for d in r.get("daily") or r.get("daily_log") or []:
        if str(d.get("day")) == "2025-09-10":
            day = d
            break
    print(f"\n=== {label} ===")
    print(f"entries_sep10={len(entries)} side={dict(by_side)} by_hour={dict(sorted(by_h.items()))}")
    if day:
        print(
            f"daily: pnl={day.get('day_pnl')} ret%={day.get('day_ret_pct')} "
            f"ent={day.get('n_enter')} sl={day.get('n_sl')} open={day.get('n_open')} "
            f"eq={day.get('eq')} mtm={day.get('mtm')}"
        )
    print(f"skips/totals: {skips}")
    return entries


def keyset(entries):
    return [(int(t["entry_ts"]), str(t["inst"]), str(t.get("side"))) for t in entries]


def main():
    maps, stamps_all, ib, stack, gates = load_maps()
    sep10 = ms("2025-09-10")
    sep11 = ms("2025-09-11")
    stamps_year = [t for t in stamps_all if ms("2025-09-01") <= t < sep11]
    stamps_iso = [t for t in stamps_all if sep10 <= t < sep11]
    print(f"stamps year={len(stamps_year)} iso={len(stamps_iso)}")

    # 1) iso empty eq500
    r_iso = sim(maps, stamps_iso, ib, stack, gates, eq0=500.0, label="iso500", daily_reset=True)
    e_iso = summarize("iso500 empty", r_iso, sep10_entries(r_iso.get("trades")))

    # 2) iso empty eq696.5 (year Sep9 mtm)
    r_iso2 = sim(maps, stamps_iso, ib, stack, gates, eq0=696.5, label="iso696", daily_reset=True)
    e_iso2 = summarize("iso696 empty", r_iso2, sep10_entries(r_iso2.get("trades")))

    # 3) year path with daily_reset
    r_yr = sim(maps, stamps_year, ib, stack, gates, eq0=500.0, label="year", daily_reset=True)
    e_yr = summarize("year→Sep10 drc", r_yr, sep10_entries(r_yr.get("trades")))

    # 4) year path WITHOUT daily_reset (control)
    r_yr0 = sim(maps, stamps_year, ib, stack, gates, eq0=500.0, label="year0", daily_reset=False)
    e_yr0 = summarize("year→Sep10 NO drc", r_yr0, sep10_entries(r_yr0.get("trades")))

    def diff(a, b, name_a, name_b):
        ka, kb = keyset(a), keyset(b)
        sa, sb = set(ka), set(kb)
        print(f"\n--- diff {name_a} vs {name_b} ---")
        print(f"only_{name_a}={len(sa - sb)} only_{name_b}={len(sb - sa)} common={len(sa & sb)}")
        only_a = sorted(sa - sb)[:15]
        only_b = sorted(sb - sa)[:15]
        for x in only_a:
            print(f"  only {name_a}: {bj(x[0])} {x[2]} {x[1]}")
        for x in only_b:
            print(f"  only {name_b}: {bj(x[0])} {x[2]} {x[1]}")
        # first divergence in time-ordered lists
        for i, (xa, xb) in enumerate(zip(ka, kb)):
            if xa != xb:
                print(f"  first_seq_diverge@{i}: {name_a}={bj(xa[0])} {xa[2]} {xa[1]} | {name_b}={bj(xb[0])} {xb[2]} {xb[1]}")
                break
        else:
            if len(ka) != len(kb):
                print(f"  prefix_same then length {len(ka)} vs {len(kb)}")
            else:
                print("  sequences IDENTICAL")

    diff(e_iso, e_iso2, "iso500", "iso696")
    diff(e_iso, e_yr, "iso500", "year")
    diff(e_iso2, e_yr, "iso696", "year")
    diff(e_yr, e_yr0, "year_drc", "year_nodrc")


if __name__ == "__main__":
    main()
