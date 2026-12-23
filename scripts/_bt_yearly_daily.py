#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网复利+cool：按自然年拆分每日权益变化。"""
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
OUT_DIR = ROOT / "runs" / "bt_flows" / "yearly_daily"
OUT_TXT = ROOT / "runs" / "bt_flows" / "yearly_daily.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "yearly_daily.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40


def universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])


def load_panel(uni: list[str], min_bars: int = 200) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= min_bars:
            panel[inst] = rows
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def year_bounds(year: int) -> tuple[int, int]:
    t0 = datetime(year, 1, 1, tzinfo=BJ)
    t1 = datetime(year + 1, 1, 1, tzinfo=BJ)
    return int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)


def simulate_year(legs: list[dict], *, year: int) -> dict:
    t0, t1 = year_bounds(year)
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

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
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
                    "eq_after": round(eq, 4),
                    "n": len(grp),
                    "sl_frac": round(sl_frac, 4),
                    "past5": round(past5, 4),
                }
            )
            continue
        budget = eq * FRAC / N_WIN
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

    by_day_sess: dict[str, list] = defaultdict(list)
    for s in sessions:
        by_day_sess[s["day"]].append(s)

    d0 = datetime(year, 1, 1, tzinfo=BJ).date()
    d1 = datetime(year + 1, 1, 1, tzinfo=BJ).date()
    # clip incomplete current year to last available leg day
    if wlegs:
        last_day = max(x["day"] for x in wlegs)
        last_d = datetime.fromisoformat(last_day).date()
        if last_d < d1:
            # keep full calendar through last day of data only if year incomplete
            pass
    today_bj = datetime.now(BJ).date()
    if year == today_bj.year:
        d1 = min(d1, today_bj + timedelta(days=1))

    daily = []
    eq_cursor = float(EQ0)
    cur = d0
    while cur < d1:
        ds = cur.isoformat()
        sess = by_day_sess.get(ds) or []
        day_pnl = sum(float(s["pnl"]) for s in sess)
        n_trade = sum(1 for s in sess if s["action"] == "trade")
        n_skip = sum(1 for s in sess if s["action"] == "cool_skip")
        if sess:
            eq_cursor = float(sess[-1]["eq_after"])
        base = eq_cursor - day_pnl
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
                "eq_close": round(eq_cursor, 4),
                "n_trade": n_trade,
                "n_cool_skip": n_skip,
                "chg_pct": round(day_pnl / base * 100, 4) if base > 1e-9 else 0.0,
            }
        )
        if blew and eq_cursor <= 0:
            cur += timedelta(days=1)
            while cur < d1:
                daily.append(
                    {
                        "day": cur.isoformat(),
                        "pnl": 0.0,
                        "eq_close": 0.0,
                        "n_trade": 0,
                        "n_cool_skip": 0,
                        "chg_pct": 0.0,
                    }
                )
                cur += timedelta(days=1)
            break
        cur += timedelta(days=1)

    return {
        "year": year,
        "start": d0.isoformat(),
        "end_exclusive": d1.isoformat(),
        "equity0": EQ0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "blew": blew,
        "n_legs": len(wlegs),
        "n_trade_sessions": sum(1 for s in sessions if s["action"] == "trade"),
        "n_cool_skip": sum(1 for s in sessions if s["action"] == "cool_skip"),
        "daily": daily,
    }


def main() -> int:
    print("loading panel + legs…", flush=True)
    panel = load_panel(universe())
    legs = build_legs(panel)
    years = sorted({int(x["day"][:4]) for x in legs})
    print(f"years={years}", flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    lines = [
        "现网实盘复利+cool · 按自然年每日权益",
        f"eq0={EQ0} 5x SL10% cool≥40% BJ00+01 · 每年独立从{EQ0}起步",
        f"分年CSV: {OUT_DIR}",
        "",
    ]

    for y in years:
        print(f"year {y}…", flush=True)
        r = simulate_year(legs, year=y)
        results.append(r)
        csv_path = OUT_DIR / f"{y}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            f.write("day,pnl,eq_close,chg_pct,n_trade,n_cool_skip\n")
            for row in r["daily"]:
                f.write(
                    f"{row['day']},{row['pnl']},{row['eq_close']},{row['chg_pct']},"
                    f"{row['n_trade']},{row['n_cool_skip']}\n"
                )
        lines.append(
            f"===== {y}年 | 期末={r['equity_end']:.2f} pnl={r['pnl']:+.2f} "
            f"DD={r['dd']}% min={r['min_eq']:.2f} tr={r['n_trade_sessions']} "
            f"skip={r['n_cool_skip']} days={len(r['daily'])} ====="
        )
        lines.append("day,pnl,eq_close,chg_pct%,n_trade,n_cool_skip")
        for row in r["daily"]:
            lines.append(
                f"{row['day']},{row['pnl']:.4f},{row['eq_close']:.4f},"
                f"{row['chg_pct']:.4f},{row['n_trade']},{row['n_cool_skip']}"
            )
        lines.append("")

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps({"equity0": EQ0, "years": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    for y in years:
        print(f"  {OUT_DIR / f'{y}.csv'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
