#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jan26 loss autopsy: daily killers + keep_trades side/reason for rcfe_fc2."""
from __future__ import annotations

import csv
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

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"


def ms(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def scan_dailies() -> None:
    print("=== daily killers (rcfe_fc2 / both_fc2 / dxon_fc2) ===")
    for v in ("rcfe_fc2", "rcfe_both_fc2", "rcfe_dxon_fc2"):
        p = FLOW / f"F_flip05_sl10_stars5_fc234_s8_jan26_eq500_min100_{v}_jan26_daily.csv"
        if not p.exists():
            print(v, "MISSING", p.name)
            continue
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        bad = []
        for r in rows:
            pnl = float(r.get("当日盈亏") or 0)
            if pnl <= -20:
                bad.append(
                    (
                        r.get("日期"),
                        pnl,
                        float(r.get("市值权益") or 0),
                        int(float(r.get("当日开仓") or 0)),
                        int(float(r.get("当日止损") or 0)),
                        int(float(r.get("当日移动止损") or 0)),
                    )
                )
        bad.sort(key=lambda x: x[1])
        print(f"\n-- {v} worst days --")
        for d, pnl, mtm, ent, sl, trail in bad[:12]:
            print(
                f"  {d} pnl={pnl:+.1f} mtm={mtm:.1f} ent={ent} trail={trail} sl={sl}"
            )
        if rows:
            last = rows[-1]
            print(
                f"  END {last.get('日期')} mtm={float(last.get('市值权益') or 0):.1f}"
            )


def trades_autopsy() -> None:
    print("\n=== keep_trades rcfe_fc2 Jan1-31 ===")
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
    from bt_intrabar import IntraBarResolver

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
    print(f"eq={r.get('equity_end')} n_trades={len(trades)}")
    print(
        f"n_major_flat={r.get('n_major_flat')} cool_skip={r.get('n_skip_major_flat_cool')} "
        f"n_sl={r.get('n_sl')} n_trail={r.get('n_trail')}"
    )

    by_reason: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_side: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_day_side: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})

    def day_of(t: dict, field: str) -> str:
        ts = t.get(field)
        if ts:
            return datetime.fromtimestamp(int(ts) / 1000, BJ).strftime("%Y-%m-%d")
        return ""

    for t in trades:
        side = str(t.get("side") or "?")
        reason = str(t.get("reason") or "?")
        pnl = float(t.get("pnl") or 0)
        if pnl == 0 and t.get("ret") is not None and t.get("margin") is not None:
            pnl = float(t["ret"]) * float(t["margin"])
        by_reason[f"{side}/{reason}"]["n"] += 1
        by_reason[f"{side}/{reason}"]["pnl"] += pnl
        by_side[side]["n"] += 1
        by_side[side]["pnl"] += pnl
        xd = day_of(t, "exit_ts") or t.get("day") or ""
        by_day_side[f"{xd}/{side}"]["n"] += 1
        by_day_side[f"{xd}/{side}"]["pnl"] += pnl

    print("\n-- by side --")
    for k, v in sorted(by_side.items(), key=lambda x: x[1]["pnl"]):
        print(f"  {k:8} n={v['n']:4} pnl={v['pnl']:+.1f}")
    print("\n-- by side/reason (worst first) --")
    for k, v in sorted(by_reason.items(), key=lambda x: x[1]["pnl"])[:15]:
        print(f"  {k:28} n={v['n']:3} pnl={v['pnl']:+.1f}")

    # top loss days by trade pnl
    day_pnl: dict = defaultdict(float)
    for t in trades:
        xd = day_of(t, "exit_ts") or str(t.get("day") or "")
        pnl = float(t.get("pnl") or 0)
        if pnl == 0 and t.get("ret") is not None and t.get("margin") is not None:
            pnl = float(t["ret"]) * float(t["margin"])
        day_pnl[xd] += pnl
    print("\n-- trade-pnl by exit day (worst) --")
    for d, pnl in sorted(day_pnl.items(), key=lambda x: x[1])[:10]:
        print(f"  {d} pnl={pnl:+.1f}")
        for side in ("long", "short"):
            v = by_day_side.get(f"{d}/{side}")
            if v:
                print(f"    {side}: n={v['n']} pnl={v['pnl']:+.1f}")


def btc_month() -> None:
    print("\n=== BTC Jan26 day_open path (big days) ===")
    import json

    rows = json.loads(
        (ROOT / "data" / "candles" / "BTC_USDT_SWAP_1H.json").read_text(encoding="utf-8")
    )
    for day in [
        "2026-01-02",
        "2026-01-05",
        "2026-01-07",
        "2026-01-08",
        "2026-01-13",
        "2026-01-14",
        "2026-01-20",
        "2026-01-21",
        "2026-01-28",
        "2026-01-30",
    ]:
        t0 = ms(day)
        xs = [r for r in rows if t0 <= int(r[0]) < t0 + 86400000]
        if not xs:
            print(day, "no data")
            continue
        o0 = float(xs[0][1])
        mx = max(float(r[2]) for r in xs)
        mn = min(float(r[3]) for r in xs)
        c = float(xs[-1][4])
        print(
            f"{day} close={c / o0 - 1:+.2%} max={mx / o0 - 1:+.2%} min={mn / o0 - 1:+.2%}"
        )


if __name__ == "__main__":
    scan_dailies()
    btc_month()
    trades_autopsy()
