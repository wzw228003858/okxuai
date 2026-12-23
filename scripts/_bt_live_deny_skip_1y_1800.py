#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网 deny_skip 复利 · 近1年 · 本金1800U · 每日权益+开仓币种。"""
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
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_JSON = OUT_DIR / "live_deny_skip_1y_500.json"
OUT_TXT = OUT_DIR / "live_deny_skip_1y_500.txt"
OUT_DAILY = OUT_DIR / "live_deny_skip_1y_500_daily.csv"
OUT_LEGS = OUT_DIR / "live_deny_skip_1y_500_legs.csv"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365


def load_deny() -> set[str]:
    p = ROOT / "runs" / "universe_wf_deny.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    return set(raw.get("instruments") or [])


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
    return [x["instId"] for x in items]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_legs(panel: dict) -> list[dict]:
    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    n_tr = n_sk = 0
    blew = False
    sessions: list[dict] = []
    leg_rows: list[dict] = []

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append((x, ret, reason))
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        bases = [x["inst"].split("-")[0] for x in grp]
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "eq_before": round(eq, 4),
                    "eq_after": round(eq, 4),
                    "coins": bases,
                    "n": len(grp),
                    "sl_frac": round(sl_frac, 4),
                    "past5": None if past5 is None else round(past5, 4),
                }
            )
            continue
        n_tr += 1
        margin = eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        sess_pnl = 0.0
        eq_before = eq
        for x, ret, reason in rets:
            pnl = notional * ret - notional * FEE * 2
            sess_pnl += pnl
            leg_rows.append(
                {
                    "day": day,
                    "hour": hour,
                    "inst": x["inst"],
                    "base": x["inst"].split("-")[0],
                    "rank_ret": round(float(x.get("rank_ret") or 0) * 100, 3),
                    "ret_pct": round(ret * 100, 3),
                    "reason": reason,
                    "pnl": round(pnl, 4),
                    "eq_before": round(eq_before, 4),
                }
            )
        eq += sess_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(sess_pnl, 4),
                "eq_before": round(eq_before, 4),
                "eq_after": round(eq, 4),
                "coins": bases,
                "n": len(grp),
                "sl_frac": round(sl_frac, 4),
                "past5": None if past5 is None else round(past5, 4),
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
    eq_c = float(EQ0)
    cur = d0
    while cur < d1:
        ds = cur.isoformat()
        sess = by_day.get(ds) or []
        day_pnl = sum(float(s["pnl"]) for s in sess)
        traded = [s for s in sess if s["action"] == "trade"]
        cooled = [s for s in sess if s["action"] == "cool_skip"]
        coins_trade = []
        for s in traded:
            coins_trade.extend(s["coins"])
        coins_cool = []
        for s in cooled:
            coins_cool.extend(s["coins"])
        if sess:
            eq_c = float(sess[-1]["eq_after"])
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
                "eq_close": round(eq_c, 4),
                "n_trade_sess": len(traded),
                "n_cool_skip": len(cooled),
                "coins_opened": ",".join(coins_trade) if coins_trade else "",
                "coins_cool_shadow": ",".join(coins_cool) if coins_cool else "",
                "sessions": [
                    {
                        "hour": s["hour"],
                        "action": s["action"],
                        "pnl": s["pnl"],
                        "coins": ",".join(s["coins"]),
                        "eq_after": s["eq_after"],
                    }
                    for s in sess
                ],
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
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "blew": blew,
        "daily": daily,
        "sessions": sessions,
        "legs": leg_rows,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    deny = load_deny()
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    print(f"deny n={len(deny)} eq0={EQ0} window={d0}→{d1}", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs = build_legs(panel)
    print(f"legs={len(legs)}", flush=True)

    r = simulate(legs, t0=t0, t1=t1, skip=deny)

    # text: summary + every day with activity + full daily compact
    lines = [
        f"现网 deny_skip 复利 · 近1年 · 本金{EQ0:.0f}U",
        f"窗口 {d0} → {d1}",
        "规则: 全市场1H打榜 BJ00+01 Top3→gate 5x SL10% cool≥40% margin=eq*0.95/2/n; skip deny",
        f"deny({len(deny)}): {', '.join(sorted(x.split('-')[0] for x in deny))}",
        f"end={r['equity_end']} pnl={r['pnl']:+.2f} ret={r['ret_pct']:+.1f}% "
        f"DD={r['dd']}% min={r['min_eq']} peak={r['peak']} "
        f"tr={r['n_tr']} cool_skip={r['n_sk']} legs={r['n_legs']} blew={r['blew']}",
        "",
        "=== 有开仓/冷却的日期（权益变动 + 币种）===",
    ]
    for row in r["daily"]:
        if not row["n_trade_sess"] and not row["n_cool_skip"]:
            continue
        parts = [f"{row['day']}  pnl={row['pnl']:+.2f}  eq={row['eq_close']:.2f}"]
        if row["coins_opened"]:
            parts.append(f"开仓[{row['coins_opened']}]")
        if row["coins_cool_shadow"]:
            parts.append(f"冷却影子[{row['coins_cool_shadow']}]")
        for s in row["sessions"]:
            parts.append(
                f"  H{s['hour']:02d} {s['action']} coins={s['coins']} "
                f"pnl={s['pnl']:+.2f} eq={s['eq_after']:.2f}"
            )
        lines.append("\n".join(parts) if len(parts) > 1 else parts[0])
        lines.append("")

    lines.append("=== 每日权益（含空仓日）===")
    lines.append("day,pnl,eq_close,n_trade_sess,n_cool_skip,coins_opened")
    for row in r["daily"]:
        lines.append(
            f"{row['day']},{row['pnl']:.4f},{row['eq_close']:.4f},"
            f"{row['n_trade_sess']},{row['n_cool_skip']},{row['coins_opened']}"
        )

    report = {
        "window": {"start": d0, "end": d1, "days": DAYS},
        "rules": "deny_skip compound live-aligned 1H board",
        "eq0": EQ0,
        "deny": sorted(deny),
        "summary": {k: v for k, v in r.items() if k not in ("daily", "sessions", "legs")},
        "daily": r["daily"],
        "sessions": r["sessions"],
        "legs": r["legs"],
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with OUT_DAILY.open("w", encoding="utf-8") as f:
        f.write("day,pnl,eq_close,n_trade_sess,n_cool_skip,coins_opened,coins_cool_shadow\n")
        for row in r["daily"]:
            f.write(
                f"{row['day']},{row['pnl']},{row['eq_close']},{row['n_trade_sess']},"
                f"{row['n_cool_skip']},{row['coins_opened']},{row['coins_cool_shadow']}\n"
            )
    with OUT_LEGS.open("w", encoding="utf-8") as f:
        f.write("day,hour,base,inst,rank_ret_pct,ret_pct,reason,pnl,eq_before\n")
        for x in r["legs"]:
            f.write(
                f"{x['day']},{x['hour']},{x['base']},{x['inst']},{x['rank_ret']},"
                f"{x['ret_pct']},{x['reason']},{x['pnl']},{x['eq_before']}\n"
            )

    print(
        f"SUMMARY end={r['equity_end']} pnl={r['pnl']:+.2f} DD={r['dd']}% "
        f"min={r['min_eq']} tr={r['n_tr']} sk={r['n_sk']}",
        flush=True,
    )
    print(f"wrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_DAILY}", flush=True)
    print(f"wrote {OUT_LEGS}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
