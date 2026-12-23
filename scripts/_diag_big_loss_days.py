#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose big-loss days on sticky_noot base_live + Sep18-like bounce days."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
FOUR = 4 * HOUR


def _load_daily(lab: str) -> list[dict]:
    p = FLOW / f"F_sl10_ma5_4h_thr_sticky_noot_precise1m_eq500_last1y_{lab}_daily.csv"
    return list(csv.DictReader(p.open(encoding="utf-8-sig")))


def _btc_1h() -> list:
    return json.loads((ROOT / "data" / "candles" / "BTC_USDT_SWAP_1H.json").read_text(encoding="utf-8"))


def _day_ohlc(rows: list, day: str) -> dict | None:
    t0 = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)
    t1 = t0 + 86_400_000
    xs = [r for r in rows if t0 <= int(r[0]) < t1]
    if not xs:
        return None
    o = float(xs[0][1])
    h = max(float(r[2]) for r in xs)
    l = min(float(r[3]) for r in xs)
    c = float(xs[-1][4])
    # path: max rally from running low / max drop from running high within day
    run_lo = o
    run_hi = o
    max_up = 0.0
    max_dn = 0.0
    for r in xs:
        hi, lo, cl = float(r[2]), float(r[3]), float(r[4])
        run_lo = min(run_lo, lo)
        run_hi = max(run_hi, hi)
        max_up = max(max_up, hi / run_lo - 1.0 if run_lo > 0 else 0)
        max_dn = max(max_dn, run_hi / lo - 1.0 if lo > 0 else 0)
        # also vs day open
    up_from_open = (h / o - 1.0) if o > 0 else 0
    dn_from_open = (o / l - 1.0) if l > 0 else 0
    return {
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "ret": c / o - 1.0 if o > 0 else 0,
        "up_from_open": up_from_open,
        "dn_from_open": dn_from_open,
        "max_path_up": max_up,
        "max_path_dn": max_dn,
    }


def _ma5_slope_map(rows: list) -> dict[int, float]:
    by: dict[int, float] = {}
    for r in rows:
        ts = int(r[0])
        by[(ts // FOUR) * FOUR] = float(r[4])
    opens = sorted(by)
    out: dict[int, float] = {}
    for i in range(5, len(opens)):
        # slope as of hour opens that use last_open=opens[i]
        last_open = opens[i]
        closes = [by[opens[j]] for j in range(i - 5, i + 1)]
        ma_prev = sum(closes[0:5]) / 5.0
        ma_now = sum(closes[1:6]) / 5.0
        if ma_prev <= 0:
            continue
        slope = ma_now / ma_prev - 1.0
        # any hour in (last_open, last_open+FOUR] uses this last completed 4H
        # engine at hour_ts: last_open = floor4(hour)-FOUR
        # so for hour in [last_open+FOUR, last_open+2*FOUR)
        for h in range(last_open + FOUR, last_open + 2 * FOUR, HOUR):
            out[h] = slope
    return out


def main() -> int:
    btc = _btc_1h()
    base = _load_daily("base_live")
    thr02 = _load_daily("ma5_thr0p2pct")

    # --- big loss days on base ---
    loss_days = []
    for r in base:
        pnl = float(r["当日盈亏"])
        ret = float(r["当日收益率%"]) / 100.0
        if pnl <= -40 or ret <= -0.08:
            day = r["日期"]
            b = _day_ohlc(btc, day)
            loss_days.append(
                {
                    "day": day,
                    "pnl": pnl,
                    "ret": ret,
                    "ent": int(r["当日开仓"]),
                    "tp": int(r["当日止盈"]),
                    "sl": int(r["当日止损"]),
                    "eod": int(r["日终持仓"]),
                    "btc_ret": b["ret"] if b else None,
                    "btc_up": b["up_from_open"] if b else None,
                    "btc_dn": b["dn_from_open"] if b else None,
                }
            )

    print("=== base_live big-loss days (pnl<=-40 or ret<=-8%) ===")
    print(f"{'day':12} {'pnl':>8} {'ret%':>7} {'ent':>4} {'tp':>3} {'sl':>3} {'btc%':>7} {'up%':>6} {'dn%':>6}")
    for x in loss_days:
        br = (x["btc_ret"] or 0) * 100
        bu = (x["btc_up"] or 0) * 100
        bd = (x["btc_dn"] or 0) * 100
        print(
            f"{x['day']:12} {x['pnl']:8.1f} {x['ret']*100:7.1f} {x['ent']:4d} {x['tp']:3d} {x['sl']:3d} "
            f"{br:7.2f} {bu:6.2f} {bd:6.2f}"
        )

    n = len(loss_days) or 1
    bounce = sum(1 for x in loss_days if (x["btc_ret"] or 0) > 0.005)
    bounce_up = sum(1 for x in loss_days if (x["btc_up"] or 0) >= 0.01)
    heavy_sl = sum(1 for x in loss_days if x["sl"] >= 2)
    print(
        f"\nn_big_loss={len(loss_days)} BTC_day_up>0.5%={bounce}/{len(loss_days)} "
        f"BTC_intraday_up>=1%={bounce_up}/{len(loss_days)} sl>=2={heavy_sl}/{len(loss_days)}"
    )

    # --- Sep18-like: base loses while thr0.2 earns ---
    print("\n=== days base pnl<0 AND thr0.2 pnl>0 (Sep18-like) ===")
    by_base = {r["日期"]: r for r in base}
    by_02 = {r["日期"]: r for r in thr02}
    alike = []
    for day, rb in by_base.items():
        r2 = by_02.get(day)
        if not r2:
            continue
        pb, p2 = float(rb["当日盈亏"]), float(r2["当日盈亏"])
        if pb < -20 and p2 > 20:
            b = _day_ohlc(btc, day)
            alike.append((day, pb, p2, b))
            br = (b["ret"] * 100) if b else 0
            print(
                f"{day} base={pb:+.1f} thr02={p2:+.1f} btc={br:+.2f}% "
                f"base_sl={rb['当日止损']} thr02_tp={r2['当日止盈']}/{r2['当日开仓']}"
            )
    print(f"count_sep18_like={len(alike)}")

    # opposite: thr02 loses while base gains
    print("\n=== days thr0.2 loses AND base gains ===")
    opp = 0
    for day, rb in by_base.items():
        r2 = by_02.get(day)
        if not r2:
            continue
        pb, p2 = float(rb["当日盈亏"]), float(r2["当日盈亏"])
        if p2 < -20 and pb > 20:
            b = _day_ohlc(btc, day)
            br = (b["ret"] * 100) if b else 0
            print(f"{day} base={pb:+.1f} thr02={p2:+.1f} btc={br:+.2f}%")
            opp += 1
    print(f"count_opposite={opp}")

    # cumulative until both stop
    def cum(rows):
        return sum(float(r["当日盈亏"]) for r in rows)

    print(f"\nsum_daily_pnl base={cum(base):+.1f} thr02={cum(thr02):+.1f}")
    print(f"end_mtm base={float(base[-1]['市值权益']):.1f} thr02={float(thr02[-1]['市值权益']):.1f}")
    print(f"stop_day base={base[-1]['日期']} thr02={thr02[-1]['日期']}")

    # classification of loss days
    print("\n=== loss-day taxonomy (base) ===")
    for label, pred in [
        ("BTC_up_day_short_bleed", lambda x: (x["btc_ret"] or 0) > 0.005 and x["sl"] >= 1),
        ("BTC_flat_or_down_still_bleed", lambda x: (x["btc_ret"] or 0) <= 0.005),
        ("many_entries_few_tp", lambda x: x["ent"] >= 10 and x["tp"] <= x["ent"] * 0.3),
        ("sl_heavy", lambda x: x["sl"] >= 2),
        ("intraday_BTC_up>=1.5%", lambda x: (x["btc_up"] or 0) >= 0.015),
    ]:
        hit = [x for x in loss_days if pred(x)]
        print(f"{label}: {len(hit)}/{len(loss_days)} days pnl_sum={sum(x['pnl'] for x in hit):+.1f}")
        for x in hit[:8]:
            print(f"  {x['day']} pnl={x['pnl']:+.1f} btc={(x['btc_ret'] or 0)*100:+.2f}% sl={x['sl']} ent={x['ent']} tp={x['tp']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
