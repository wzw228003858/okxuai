#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网实盘回测 · 最近一年 · 本金1690U · 复利 + 资金费率。"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ["OKX_BASE_URL"] = "https://www.okx.cab"

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.funding import (  # noqa: E402
    estimate_exit_ms,
    extend_stored_funding,
    funding_index,
    load_stored_funding,
    sum_funding_rates,
)
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_JSON = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690_funding.json"
OUT_TXT = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690_funding.txt"
OUT_DAILY = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690_funding_daily.csv"

EQ0 = 1690.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365
HOLD_MS = 24 * 3600 * 1000


def live_uni() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])[:40]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
    return panel


def build_maps(panel: dict) -> dict[str, dict[int, list]]:
    maps: dict[str, dict[int, list]] = {}
    for inst, rows in panel.items():
        m = {}
        for r in rows:
            m[int(r[0])] = r
        maps[inst] = m
    return maps


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def exit_ms_hourly(x: dict, maps: dict[str, dict[int, list]], *, sl: float) -> tuple[int, str]:
    """Walk 1H bars after entry until SL high (short) or +24h."""
    entry = int(x["ts"])
    end = entry + HOLD_MS
    o = float(x["o"])
    if o <= 0:
        return end, "eod"
    sl_px = o * (1.0 + sl)
    m = maps.get(x["inst"]) or {}
    t = entry
    while t < end:
        row = m.get(t)
        if row is not None:
            try:
                hi = float(row[2])
            except Exception:
                hi = 0.0
            if hi >= sl_px:
                # SL assumed at end of this hour bar
                return min(t + 3_600_000, end), "sl"
        t += 3_600_000
    # fallback to aggregated path OHLC
    ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", sl)
    if reason == "sl":
        return estimate_exit_ms(
            entry_ms=entry, o=o, h=float(x["h"]), l=float(x["l"]), c=float(x["c"]),
            side="sell", sl=sl, hold_ms=HOLD_MS,
        )
    return end, "eod"


def ensure_funding(uni: list[str], days: float = 400.0) -> dict[str, list[tuple[int, float]]]:
    out: dict[str, list[tuple[int, float]]] = {}
    for i, inst in enumerate(uni, 1):
        t0 = time.time()
        try:
            rows = extend_stored_funding(inst, target_days=days, pause=0.06)
            idx = funding_index(rows)
            out[inst] = idx
            print(f"  funding [{i}/{len(uni)}] {inst}: n={len(idx)} ({time.time()-t0:.1f}s)", flush=True)
        except Exception as e:
            # keep whatever is on disk
            idx = funding_index(load_stored_funding(inst))
            out[inst] = idx
            print(f"  funding [{i}/{len(uni)}] {inst}: FAIL {e} kept={len(idx)}", flush=True)
    return out


def simulate(
    legs: list[dict],
    *,
    t0: int,
    t1: int,
    maps: dict[str, dict[int, list]],
    fund_idx: dict[str, list[tuple[int, float]]],
    use_funding: bool,
) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    sessions: list[dict] = []
    blew = False
    fund_pnl_total = 0.0
    trade_pnl_total = 0.0

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq < 50:
            break
        n_sl = 0
        scored = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            n_sl += int(reason == "sl")
            scored.append((x, ret, reason))
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "fund_pnl": 0.0,
                    "trade_pnl": 0.0,
                    "eq_after": round(eq, 4),
                }
            )
            continue

        budget = eq * FRAC / N_WIN
        margin = budget / len(grp)
        trade_pnl = 0.0
        fund_pnl = 0.0
        for x, ret, reason in scored:
            notional = margin * LEVER
            trade_pnl += notional * ret - notional * FEE * 2
            if use_funding:
                exit_ms, _ = exit_ms_hourly(x, maps, sl=SL)
                rate_sum = sum_funding_rates(fund_idx.get(x["inst"]) or [], int(x["ts"]), exit_ms)
                # short: positive fundingRate => receive
                fund_pnl += notional * rate_sum
        pnl = trade_pnl + fund_pnl
        eq += pnl
        trade_pnl_total += trade_pnl
        fund_pnl_total += fund_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(pnl, 4),
                "trade_pnl": round(trade_pnl, 4),
                "fund_pnl": round(fund_pnl, 4),
                "eq_after": round(eq, 4),
                "n": len(grp),
                "sl_frac": round(sl_frac, 4),
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    by_day: dict[str, list] = defaultdict(list)
    for s in sessions:
        by_day[s["day"]].append(s)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).date()
    d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).date()
    daily = []
    eq_cursor = float(EQ0)
    cur = d0
    while cur < d1:
        ds = cur.isoformat()
        sess = by_day.get(ds) or []
        day_pnl = sum(float(s["pnl"]) for s in sess)
        day_fund = sum(float(s.get("fund_pnl") or 0) for s in sess)
        if sess:
            eq_cursor = float(sess[-1]["eq_after"])
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
                "fund_pnl": round(day_fund, 4),
                "eq_close": round(eq_cursor, 4),
                "n_trade": sum(1 for s in sess if s["action"] == "trade"),
                "n_cool_skip": sum(1 for s in sess if s["action"] == "cool_skip"),
            }
        )
        cur += timedelta(days=1)

    return {
        "equity0": EQ0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
        "trade_pnl": round(trade_pnl_total, 2),
        "funding_pnl": round(fund_pnl_total, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "blew": blew,
        "n_trade": sum(1 for s in sessions if s["action"] == "trade"),
        "n_cool_skip": sum(1 for s in sessions if s["action"] == "cool_skip"),
        "n_legs": len(wlegs),
        "use_funding": use_funding,
        "daily": daily,
    }


def main() -> int:
    skip_fetch = "--skip-fetch" in sys.argv
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    uni = live_uni()
    print(f"universe={len(uni)} window={d0}→{d1} eq0={EQ0}", flush=True)
    panel = load_panel(uni)
    maps = build_maps(panel)
    legs = build_legs(panel)
    print(f"panel={len(panel)} legs_all={len(legs)}", flush=True)

    if skip_fetch:
        fund_idx = {inst: funding_index(load_stored_funding(inst)) for inst in uni}
        print(f"skip-fetch funding loaded: {sum(len(v) for v in fund_idx.values())} rows", flush=True)
    else:
        print("fetch funding history…", flush=True)
        fund_idx = ensure_funding(uni, days=400.0)

    no_f = simulate(legs, t0=t0, t1=t1, maps=maps, fund_idx=fund_idx, use_funding=False)
    with_f = simulate(legs, t0=t0, t1=t1, maps=maps, fund_idx=fund_idx, use_funding=True)

    report = {
        "window": {"start": d0, "end": d1, "days": DAYS},
        "rules": "BJ00+01 top3→gate 5x SL10% cool≥40% equity*0.95/2/n compound + OKX funding",
        "universe": uni,
        "without_funding": {k: v for k, v in no_f.items() if k != "daily"},
        "with_funding": {k: v for k, v in with_f.items() if k != "daily"},
        "daily_with_funding": with_f["daily"],
    }

    lines = [
        f"现网实盘回测 · 最近{DAYS}天 · 本金{EQ0:.0f}U · 复利 + 资金费",
        f"区间 {d0} → {d1}",
        "规则: BJ00+01 Top3→gate | 5x SL10% | cool≥40% | equity×0.95/2/n",
        "资金费: OKX 历史 funding-rate，结算点 entry<t<=exit；空单 pnl+=notional×rate",
        f"宇宙 {len(uni)}",
        "",
        "===== 不含资金费 =====",
        f"期末 {no_f['equity_end']:.2f}  PnL {no_f['pnl']:+.2f}  收益 {no_f['ret_pct']:+.2f}%",
        f"DD {no_f['dd']}%  min {no_f['min_eq']:.2f}  tr={no_f['n_trade']} skip={no_f['n_cool_skip']}",
        "",
        "===== 含资金费（主结果）=====",
        f"期末 {with_f['equity_end']:.2f}  PnL {with_f['pnl']:+.2f}  收益 {with_f['ret_pct']:+.2f}%",
        f"其中 交易PnL {with_f['trade_pnl']:+.2f}  资金费PnL {with_f['funding_pnl']:+.2f}",
        f"DD {with_f['dd']}%  min {with_f['min_eq']:.2f}  peak {with_f['peak']:.2f}",
        f"tr={with_f['n_trade']} skip={with_f['n_cool_skip']} legs={with_f['n_legs']} blew={with_f['blew']}",
        "",
        f"差额(含费-不含) PnL {with_f['pnl'] - no_f['pnl']:+.2f}",
    ]

    with OUT_DAILY.open("w", encoding="utf-8", newline="") as f:
        f.write("day,pnl,fund_pnl,eq_close,n_trade,n_cool_skip\n")
        for row in with_f["daily"]:
            f.write(
                f"{row['day']},{row['pnl']},{row['fund_pnl']},{row['eq_close']},"
                f"{row['n_trade']},{row['n_cool_skip']}\n"
            )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
