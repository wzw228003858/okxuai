#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""3m/6m backtest after kicking high historical SL-rate names."""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

EQ0 = 500.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
LEVER = 5.0
MIN_N = 3
MAX_SL_RATE = 0.40
OUT_DIR = ROOT / "runs" / "bt_flows"


def filter_legs(legs: list[dict]) -> tuple[list[dict], list[dict]]:
    hist: dict[str, dict] = defaultdict(lambda: {"n": 0, "sl": 0})
    kept, dropped = [], []
    for x in sorted(legs, key=lambda z: (z["ts"], z["inst"])):
        h = hist[x["inst"]]
        rate = (h["sl"] / h["n"]) if h["n"] >= MIN_N else None
        kick = rate is not None and rate >= MAX_SL_RATE
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        row = {**x, "exit": reason, "past_n": h["n"], "past_sl_rate": rate}
        if kick:
            dropped.append(row)
        else:
            kept.append(row)
        h["n"] += 1
        h["sl"] += int(reason == "sl")
    return kept, dropped


def simulate(legs: list[dict]) -> dict:
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    min_at = None
    sessions = []
    n_sl = wins = 0
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        sess_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
            sess_sl += int(reason == "sl")
            n_sl += int(reason == "sl")
        eq_before = eq
        eq += pnl
        peak = max(peak, eq)
        if eq < min_eq:
            min_eq = eq
            min_at = {"day": day, "hour": hour, "eq": round(eq, 2)}
        dd = (peak - eq) / peak * 100 if peak else 0
        max_dd = max(max_dd, dd)
        wins += int(pnl > 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "n_legs": len(grp),
                "n_sl": sess_sl,
                "eq_before": round(eq_before, 2),
                "session_pnl": round(pnl, 2),
                "eq_after": round(eq, 2),
            }
        )
        if eq <= 0:
            eq = 0.0
            break
    return {
        "summary": {
            "filter": f"kick past_sl_rate>={MAX_SL_RATE:.0%} n>={MIN_N}",
            "equity0": EQ0,
            "equity_end": round(eq, 2),
            "pnl": round(eq - EQ0, 2),
            "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
            "min_eq": round(min_eq, 2),
            "min_at": min_at,
            "peak_eq": round(peak, 2),
            "max_dd_pct": round(max_dd, 2),
            "n_sessions": len(sessions),
            "n_legs": len(legs),
            "n_sl": n_sl,
            "sl_rate_pct": round(100 * n_sl / len(legs), 1) if legs else 0,
            "win_sess_pct": round(100 * wins / len(sessions), 1) if sessions else 0,
            "range": f"{sessions[0]['day']}->{sessions[-1]['day']}" if sessions else "-",
        },
        "sessions": sessions,
    }


def daily_from_sessions(sessions: list[dict]) -> list[dict]:
    by_day: OrderedDict[str, dict] = OrderedDict()
    for r in sessions:
        day = r["day"]
        if day not in by_day:
            by_day[day] = {
                "day": day,
                "eq_open": r["eq_before"],
                "day_pnl": 0.0,
                "eq_close": r["eq_after"],
                "n_sess": 0,
                "n_sl": 0,
            }
        by_day[day]["day_pnl"] += r["session_pnl"]
        by_day[day]["eq_close"] = r["eq_after"]
        by_day[day]["n_sess"] += 1
        by_day[day]["n_sl"] += r["n_sl"]
    rows = []
    for x in by_day.values():
        rows.append(
            {
                "day": x["day"],
                "eq_open": round(x["eq_open"], 2),
                "day_pnl": round(x["day_pnl"], 2),
                "eq_close": round(x["eq_close"], 2),
                "chg_pct": round(x["day_pnl"] / x["eq_open"] * 100, 2) if x["eq_open"] else 0,
                "n_sess": x["n_sess"],
                "n_sl": x["n_sl"],
            }
        )
    return rows


def window_legs(legs, n_days: int):
    days = sorted({x["day"] for x in legs})
    keep = set(days[-n_days:] if len(days) > n_days else days)
    return [x for x in legs if x["day"] in keep]


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    raw = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        raw.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    kept_all, dropped_all = filter_legs(raw)
    print(
        f"filter: past_sl>={MAX_SL_RATE:.0%} n>={MIN_N} | "
        f"raw={len(raw)} kept={len(kept_all)} dropped={len(dropped_all)}",
        flush=True,
    )

    # baseline on raw for same windows
    report = {"filter": f"past_sl_rate>={MAX_SL_RATE} n>={MIN_N}", "windows": {}}
    txt = []
    for n, lab in ((90, "3m"), (180, "6m")):
        # same calendar window as baseline (last N trade-days of raw)
        days = sorted({x["day"] for x in raw})
        keep_days = set(days[-n:] if len(days) > n else days)
        base_legs = [x for x in raw if x["day"] in keep_days]
        kick_legs = [x for x in kept_all if x["day"] in keep_days]
        base = simulate(base_legs)
        kick = simulate(kick_legs)
        daily = daily_from_sessions(kick["sessions"])
        write_csv(OUT_DIR / f"daily_equity_5x_{lab}_kickSL40.csv", daily)
        write_csv(OUT_DIR / f"flow_5x_{lab}_kickSL40_sessions.csv", kick["sessions"])
        (OUT_DIR / f"flow_5x_{lab}_kickSL40.json").write_text(
            json.dumps({"baseline": base["summary"], "kick": kick["summary"], "daily": daily}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        report["windows"][lab] = {"baseline": base["summary"], "kick": kick["summary"]}

        b, k = base["summary"], kick["summary"]
        print(
            f"\n=== {lab} ===\n"
            f"baseline: end={b['equity_end']} pnl={b['pnl']} min={b['min_eq']} "
            f"dd={b['max_dd_pct']}% sess={b['n_sessions']} legs={b['n_legs']} sl={b['n_sl']} ({b['sl_rate_pct']}%) {b['range']}\n"
            f"kickSL40: end={k['equity_end']} pnl={k['pnl']} min={k['min_eq']} "
            f"dd={k['max_dd_pct']}% sess={k['n_sessions']} legs={k['n_legs']} sl={k['n_sl']} ({k['sl_rate_pct']}%) {k['range']} "
            f"min@{ (k['min_at'] or {}).get('day') } H{(k['min_at'] or {}).get('hour')}",
            flush=True,
        )
        txt.append("=" * 64)
        txt.append(
            f"5x {lab} KICK past_sl>={MAX_SL_RATE:.0%} n>={MIN_N} | "
            f"end={k['equity_end']} pnl={k['pnl']} min={k['min_eq']} dd={k['max_dd_pct']}% "
            f"days={len(daily)} {k['range']}"
        )
        txt.append(
            f"vs baseline end={b['equity_end']} pnl={b['pnl']} min={b['min_eq']} dd={b['max_dd_pct']}%"
        )
        txt.append("=" * 64)
        txt.append(f"{'DAY':12s} {'EQ_OPEN':>12s} {'DAY_PNL':>12s} {'EQ_CLOSE':>12s} {'CHG%':>8s}  S SL")
        for r in daily:
            txt.append(
                f"{r['day']:12s} {r['eq_open']:12.2f} {r['day_pnl']:12.2f} "
                f"{r['eq_close']:12.2f} {r['chg_pct']:7.2f}%  {r['n_sess']} {r['n_sl']}"
            )
        txt.append("")

    # dropped names in 3m/6m windows
    for n, lab in ((90, "3m"), (180, "6m")):
        days = sorted({x["day"] for x in raw})
        keepd = set(days[-n:] if len(days) > n else days)
        drop_w = [x for x in dropped_all if x["day"] in keepd]
        c = Counter(x["inst"] for x in drop_w)
        print(f"\n{lab} kicked inst counts (top):", c.most_common(10), flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "daily_equity_5x_kickSL40_3m6m.txt").write_text("\n".join(txt), encoding="utf-8")
    (OUT_DIR / "kickSL40_3m6m_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nwrote {OUT_DIR / 'daily_equity_5x_kickSL40_3m6m.txt'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
