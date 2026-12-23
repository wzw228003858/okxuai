#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网实盘规则 · 最近一年 · 本金1690U。"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_JSON = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690.json"
OUT_TXT = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690.txt"
OUT_DAILY = ROOT / "runs" / "bt_flows" / "live_prod_1y_1690_daily.csv"

EQ0 = 1690.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365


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


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate(legs: list[dict], *, t0: int, t1: int, compound: bool, cool: bool) -> dict:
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
    names: set[str] = set()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if compound and eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            names.add(x["inst"])
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if cool and past5 is not None and past5 >= COOL:
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "eq_after": round(eq, 4),
                    "n": len(grp),
                    "sl_frac": round(sl_frac, 4),
                }
            )
            continue
        base_eq = eq if compound else EQ0
        budget = base_eq * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(pnl, 4),
                "eq_after": round(eq, 4),
                "n": len(grp),
                "sl_frac": round(sl_frac, 4),
                "past5": None if past5 is None else round(past5, 4),
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    # daily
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
        if sess:
            eq_cursor = float(sess[-1]["eq_after"])
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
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
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "blew": blew,
        "n_trade": sum(1 for s in sessions if s["action"] == "trade"),
        "n_cool_skip": sum(1 for s in sessions if s["action"] == "cool_skip"),
        "n_legs": len(wlegs),
        "n_names": len(names),
        "daily": daily,
        "sessions": sessions,
    }


def main() -> int:
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    uni = live_uni()
    print(f"universe={len(uni)} window={d0}→{d1} eq0={EQ0}", flush=True)
    panel = load_panel(uni)
    legs = build_legs(panel)
    print(f"panel={len(panel)} legs_all={len(legs)}", flush=True)

    compound = simulate(legs, t0=t0, t1=t1, compound=True, cool=True)

    report = {
        "window": {"start": d0, "end": d1, "days": DAYS},
        "rules": "BJ00+01 top3→gate 5x SL10% cool≥40% equity*0.95/2/n compound",
        "universe": uni,
        "panel_n": len(panel),
        "result": {k: v for k, v in compound.items() if k not in ("daily", "sessions")},
        "daily": compound["daily"],
    }

    lines = [
        f"现网实盘回测 · 最近{DAYS}天 · 本金{EQ0:.0f}U · 仅复利（无固定仓位）",
        f"区间 {d0} → {d1}",
        f"规则: BJ00+01 空跌幅Top3→gate | 5x SL10% | cool past5≥40% | 仓位 equity×0.95/2/n",
        f"宇宙 {len(uni)}: {', '.join(x.split('-')[0] for x in uni)}",
        "",
        f"期末 {compound['equity_end']:.2f}  PnL {compound['pnl']:+.2f}  "
        f"收益 {compound['ret_pct']:+.2f}%",
        f"DD {compound['dd']}%  最低权益 {compound['min_eq']:.2f}  峰值 {compound['peak']:.2f}",
        f"交易场次 {compound['n_trade']}  cool跳过 {compound['n_cool_skip']}  "
        f"legs {compound['n_legs']}  币种数 {compound['n_names']}  blew={compound['blew']}",
    ]

    with OUT_DAILY.open("w", encoding="utf-8", newline="") as f:
        f.write("day,pnl,eq_close,n_trade,n_cool_skip\n")
        for row in compound["daily"]:
            f.write(
                f"{row['day']},{row['pnl']},{row['eq_close']},"
                f"{row['n_trade']},{row['n_cool_skip']}\n"
            )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"\ndaily → {OUT_DAILY}", flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
