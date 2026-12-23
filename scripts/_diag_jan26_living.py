#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jan26 loss analysis for living ledger variants (old engine, no sidefix)."""
from __future__ import annotations

import csv
import gc
import json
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
FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_flip05_sl10_stars5_fc234_s8_jan26_eq500_min100"

LIVING = [
    "rcfe_fc2",
    "rcfe_fc3",
    "rcfe_fc4",
    "rcfe_dx12_fc2",
    "rcfe_dx12_fc3",
    "rcfe_dx12_fc4",
    "rcf_fc4",
    "rcfe_both_fc4",
]


def ms(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def scan_dailies() -> None:
    print("=== living Jan26 daily killers (pnl<=-20) ===")
    # aggregate worst days across living
    day_hits: dict[str, list] = defaultdict(list)
    for v in LIVING:
        p = FLOW / f"{TAG}_{v}_jan26_daily.csv"
        if not p.exists():
            print(f"  {v}: MISSING daily")
            continue
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        if not rows:
            continue
        end = rows[-1]
        print(
            f"\n-- {v} END {end.get('日期')} mtm={float(end.get('市值权益') or 0):.1f} --"
        )
        bad = []
        for r in rows:
            pnl = float(r.get("当日盈亏") or 0)
            if pnl <= -20:
                d = r.get("日期")
                bad.append(
                    (
                        d,
                        pnl,
                        float(r.get("市值权益") or 0),
                        int(float(r.get("当日开仓") or 0)),
                        int(float(r.get("当日止损") or 0)),
                        int(float(r.get("当日移动止损") or 0)),
                    )
                )
                day_hits[d].append((v, pnl))
        bad.sort(key=lambda x: x[1])
        for d, pnl, mtm, ent, sl, trail in bad[:8]:
            print(
                f"  {d} pnl={pnl:+.1f} mtm={mtm:.1f} ent={ent} sl={sl} trail={trail}"
            )
    print("\n=== days that hurt multiple living variants ===")
    for d, hits in sorted(day_hits.items(), key=lambda x: sum(h[1] for h in x[1])):
        if len(hits) < 3:
            continue
        avg = sum(h[1] for h in hits) / len(hits)
        print(f"  {d} n={len(hits)} avg_pnl={avg:+.1f}  " + ", ".join(f"{v}:{p:+.0f}" for v, p in hits[:6]))


def btc_jan_path() -> None:
    print("\n=== BTC/ETH Jan26 day-open path (context) ===")
    btc = json.loads((ROOT / "data/candles/BTC_USDT_SWAP_1H.json").read_text(encoding="utf-8"))
    eth = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1H.json").read_text(encoding="utf-8"))
    for day in [
        "2026-01-02",
        "2026-01-05",
        "2026-01-07",
        "2026-01-08",
        "2026-01-14",
        "2026-01-18",
        "2026-01-19",
        "2026-01-21",
        "2026-01-26",
    ]:
        t0 = ms(day)
        xs = [r for r in btc if t0 <= int(r[0]) < t0 + 86400000]
        ys = [r for r in eth if t0 <= int(r[0]) < t0 + 86400000]
        if not xs or not ys:
            continue
        bo, eo = float(xs[0][1]), float(ys[0][1])
        bc = float(xs[-1][4]) / bo - 1
        ec = float(ys[-1][4]) / eo - 1
        bmax = max(float(r[1]) for r in xs) / bo - 1
        bmin = min(float(r[1]) for r in xs) / bo - 1
        # both >= +1% / <= -1% first hour open
        both_long = both_short = None
        for br, er in zip(xs, ys):
            brt = float(br[1]) / bo - 1
            ert = float(er[1]) / eo - 1
            if both_long is None and brt >= 0.01 and ert >= 0.01:
                both_long = datetime.fromtimestamp(int(br[0]) / 1000, BJ).strftime("%H:%M")
            if both_short is None and brt <= -0.01 and ert <= -0.01:
                both_short = datetime.fromtimestamp(int(br[0]) / 1000, BJ).strftime("%H:%M")
        print(
            f"  {day} BTC close={bc:+.2%} maxO={bmax:+.2%} minO={bmin:+.2%} | "
            f"ETH close={ec:+.2%} | both+1%@ {both_long or 'NEVER'} both-1%@ {both_short or 'NEVER'}"
        )


def keep_trades_rcfe_fc2() -> None:
    print("\n=== keep_trades rcfe_fc2 Jan1-31 (structure) ===")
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
    print(
        f"eq={r.get('equity_end')} enter={r.get('n_enter')} long={r.get('n_enter_long')} "
        f"skip_tight={r.get('n_skip_regime_tight')} n_sl={r.get('n_sl')} n_trail={r.get('n_trail')} "
        f"n_major_flat={r.get('n_major_flat')} cool_skip={r.get('n_skip_major_flat_cool')}"
    )

    by_reason: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_side: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_day: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0, "long": 0, "short": 0})

    def pnl_of(t: dict) -> float:
        pnl = float(t.get("pnl") or 0)
        if pnl == 0 and t.get("ret") is not None and t.get("margin") is not None:
            pnl = float(t["ret"]) * float(t["margin"])
        return pnl

    def day_of(t: dict, field: str) -> str:
        ts = t.get(field)
        if ts:
            return datetime.fromtimestamp(int(ts) / 1000, BJ).strftime("%Y-%m-%d")
        return str(t.get("day") or "")

    for t in trades:
        side = str(t.get("side") or "?")
        reason = str(t.get("reason") or "?")
        pnl = pnl_of(t)
        by_side[side]["n"] += 1
        by_side[side]["pnl"] += pnl
        by_reason[f"{side}/{reason}"]["n"] += 1
        by_reason[f"{side}/{reason}"]["pnl"] += pnl
        xd = day_of(t, "exit_ts")
        by_day[xd]["n"] += 1
        by_day[xd]["pnl"] += pnl
        by_day[xd][side] = by_day[xd].get(side, 0) + 1

    print("\n-- by side --")
    for k, v in sorted(by_side.items(), key=lambda x: x[1]["pnl"]):
        print(f"  {k:8} n={v['n']:4} pnl={v['pnl']:+.1f}")
    print("\n-- by side/reason (worst) --")
    for k, v in sorted(by_reason.items(), key=lambda x: x[1]["pnl"])[:12]:
        print(f"  {k:28} n={v['n']:3} pnl={v['pnl']:+.1f}")
    print("\n-- exit-day trade pnl (worst 10) --")
    for d, v in sorted(by_day.items(), key=lambda x: x[1]["pnl"])[:10]:
        print(
            f"  {d} pnl={v['pnl']:+.1f} n={v['n']} "
            f"L={v.get('long', 0)} S={v.get('short', 0)}"
        )

    # dump for report
    out = {
        "eq": r.get("equity_end"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_skip_regime_tight": r.get("n_skip_regime_tight"),
        "by_side": {k: dict(v) for k, v in by_side.items()},
        "by_reason": {
            k: dict(v)
            for k, v in sorted(by_reason.items(), key=lambda x: x[1]["pnl"])[:20]
        },
    }
    (FLOW / "F_jan26_rcfe_fc2_autopsy.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        ib.drop_cache()
    except Exception:
        pass


def main() -> None:
    scan_dailies()
    btc_jan_path()
    keep_trades_rcfe_fc2()


if __name__ == "__main__":
    main()
