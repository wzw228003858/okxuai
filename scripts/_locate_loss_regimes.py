#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Locate when big losses / drawdowns cluster for night vs noon live-parity."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005


def simulate_curve(legs, n_win: int = 2):
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    rows = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(n_win)
        margin = budget / len(grp)
        pnl = 0.0
        n_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq_before = eq
        eq += pnl
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100 if peak else 0
        rows.append(
            {
                "day": grp[0]["day"],
                "hour": grp[0].get("bj_hour"),
                "eq_before": eq_before,
                "pnl": pnl,
                "eq": eq,
                "peak": peak,
                "dd": dd,
                "n_sl": n_sl,
                "n": len(grp),
                "chg": pnl / eq_before if eq_before else 0,
            }
        )
        if eq <= 0:
            break
    return rows


def daily_agg(curve):
    by = defaultdict(lambda: {"pnl": 0.0, "n_sl": 0, "eq_open": None, "eq_close": None, "peak": 0})
    for r in curve:
        d = by[r["day"]]
        if d["eq_open"] is None:
            d["eq_open"] = r["eq_before"]
        d["pnl"] += r["pnl"]
        d["n_sl"] += r["n_sl"]
        d["eq_close"] = r["eq"]
        d["peak"] = max(d["peak"], r["peak"])
    rows = []
    for day in sorted(by):
        x = by[day]
        rows.append(
            {
                "day": day,
                "pnl": x["pnl"],
                "chg": x["pnl"] / x["eq_open"] if x["eq_open"] else 0,
                "eq_open": x["eq_open"],
                "eq_close": x["eq_close"],
                "n_sl": x["n_sl"],
            }
        )
    return rows


def analyze(name, curve):
    daily = daily_agg(curve)
    if not daily:
        print(f"=== {name}: empty ===")
        return
    # worst days by chg%
    worst = sorted(daily, key=lambda r: r["chg"])[:8]
    # find max dd point
    max_dd_row = max(curve, key=lambda r: r["dd"])
    # peak then trough sequence: from peak to subsequent min before new peak
    peak_eq = EQ0
    peak_day = daily[0]["day"]
    worst_run = None
    for r in daily:
        if r["eq_close"] >= peak_eq:
            peak_eq = r["eq_close"]
            peak_day = r["day"]
            continue
        dd = (peak_eq - r["eq_close"]) / peak_eq
        if worst_run is None or dd > worst_run["dd"]:
            worst_run = {
                "peak_day": peak_day,
                "peak_eq": peak_eq,
                "trough_day": r["day"],
                "trough_eq": r["eq_close"],
                "dd": dd,
            }
    # concentration: share of total negative pnl from top-N worst days
    neg = [r for r in daily if r["pnl"] < 0]
    neg_sorted = sorted(neg, key=lambda r: r["pnl"])
    sum_neg = sum(r["pnl"] for r in neg)
    top5 = neg_sorted[:5]
    top10 = neg_sorted[:10]
    share5 = sum(r["pnl"] for r in top5) / sum_neg if sum_neg else 0
    share10 = sum(r["pnl"] for r in top10) / sum_neg if sum_neg else 0

    # month buckets of pnl
    by_m = defaultdict(float)
    for r in daily:
        by_m[r["day"][:7]] += r["pnl"]
    months = sorted(by_m.items(), key=lambda kv: kv[1])

    print(f"\n=== {name} 5x SL10% ===")
    print(
        f"days={len(daily)} end={daily[-1]['eq_close']:.1f} "
        f"neg_days={len(neg)}/{len(daily)} "
        f"top5_loss_share={share5*100:.1f}% top10_loss_share={share10*100:.1f}%"
    )
    print(
        f"maxDD point: {max_dd_row['day']} H{max_dd_row['hour']} "
        f"eq={max_dd_row['eq']:.1f} dd={max_dd_row['dd']:.1f}% "
        f"(peak={max_dd_row['peak']:.1f})"
    )
    if worst_run:
        print(
            f"worst peak->trough: {worst_run['peak_day']} ({worst_run['peak_eq']:.0f}) "
            f"-> {worst_run['trough_day']} ({worst_run['trough_eq']:.0f}) "
            f"dd={worst_run['dd']*100:.1f}%"
        )
    print("worst days:")
    for r in worst:
        print(
            f"  {r['day']}  chg={r['chg']*100:+6.1f}%  pnl={r['pnl']:+10.1f}  "
            f"eq {r['eq_open']:.0f}->{r['eq_close']:.0f}  sl={r['n_sl']}"
        )
    print("months by pnl (worst first):")
    for m, p in months[:6]:
        print(f"  {m}  {p:+.1f}")
    print("months by pnl (best):")
    for m, p in months[-3:]:
        print(f"  {m}  {p:+.1f}")


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    sets = {
        "night_H00+01": (0, 1),
        "noon_H12+13": (12, 13),
    }
    for name, hours in sets.items():
        legs = []
        for h in hours:
            snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
            legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
        # full sample until stop
        curve = simulate_curve(legs, n_win=2)
        analyze(name + " FULL", curve)
        # last 365 trade days
        days = sorted({x["day"] for x in legs})
        keep = set(days[-365:] if len(days) > 365 else days)
        curve1 = simulate_curve([x for x in legs if x["day"] in keep], n_win=2)
        analyze(name + " 12m-window", curve1)
    print(
        "\n结论提示: 若 top5/top10 loss share 很高，说明亏损高度集中在少数日期/区间，"
        "不是均匀磨损。",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
