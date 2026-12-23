#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dump 10x live-parity flows + daily equity for 1m/3m/6m/12m."""
from __future__ import annotations

import csv
import json
import sys
from collections import OrderedDict, defaultdict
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
LEVER = 10.0
OUT_DIR = ROOT / "runs" / "bt_flows"


def window_legs(legs, n_days: int):
    days_sorted = sorted({x["day"] for x in legs})
    keep = set(days_sorted[-n_days:] if len(days_sorted) > n_days else days_sorted)
    return [x for x in legs if x["day"] in keep]


def simulate(legs, *, eq0: float, lever: float) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    min_at = None
    sessions = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq <= 0:
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        n_sl = 0
        eq_before = eq
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        peak = max(peak, eq)
        if eq < min_eq:
            min_eq = eq
            min_at = {"day": day, "hour": hour, "eq": round(eq, 2), "pnl": round(pnl, 2)}
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        max_dd = max(max_dd, dd)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "n_legs": len(grp),
                "n_sl": n_sl,
                "eq_before": round(eq_before, 4),
                "session_pnl": round(pnl, 4),
                "eq_after": round(eq, 4),
            }
        )
        if eq <= 0:
            eq = 0.0
            break
    return {
        "summary": {
            "equity0": eq0,
            "equity_end": round(eq, 2),
            "pnl": round(eq - eq0, 2),
            "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
            "min_eq": round(min_eq, 2),
            "min_at": min_at,
            "peak_eq": round(peak, 2),
            "max_dd_pct": round(max_dd, 2),
            "n_sessions": len(sessions),
            "n_sl": sum(s["n_sl"] for s in sessions),
            "win_sess_pct": round(
                100 * sum(1 for s in sessions if s["session_pnl"] > 0) / len(sessions), 1
            )
            if sessions
            else 0,
            "range": f"{sessions[0]['day']}->{sessions[-1]['day']}" if sessions else "-",
            "lever": lever,
        },
        "sessions": sessions,
    }


def daily_rows(sessions: list[dict], lab: str) -> list[dict]:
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
                "window": lab,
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


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in fields})


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_daily = []
    txt = []
    index = {"name": "live_parity_10x", "eq0": EQ0, "lever": LEVER, "windows": {}}

    print(
        f"{'win':>4} {'end':>12} {'pnl':>12} {'min':>8} {'dd%':>7} {'sess':>5} "
        f"{'sl':>4} {'win%':>6} range / min_at",
        flush=True,
    )
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "12m")):
        flow = simulate(window_legs(legs, n), eq0=EQ0, lever=LEVER)
        s = flow["summary"]
        daily = daily_rows(flow["sessions"], lab)
        all_daily.extend(daily)
        write_csv(
            OUT_DIR / f"flow_10x_{lab}_sessions.csv",
            flow["sessions"],
            ["day", "hour", "n_legs", "n_sl", "eq_before", "session_pnl", "eq_after"],
        )
        write_csv(
            OUT_DIR / f"daily_equity_10x_{lab}.csv",
            daily,
            ["day", "eq_open", "day_pnl", "eq_close", "chg_pct", "n_sess", "n_sl"],
        )
        (OUT_DIR / f"flow_10x_{lab}.json").write_text(
            json.dumps({"summary": s, "sessions": flow["sessions"], "daily": daily}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        index["windows"][lab] = s
        m = s["min_at"] or {}
        print(
            f"{lab:>4} {s['equity_end']:12.1f} {s['pnl']:12.1f} {s['min_eq']:8.1f} "
            f"{s['max_dd_pct']:7.2f} {s['n_sessions']:5d} {s['n_sl']:4d} {s['win_sess_pct']:6.1f} "
            f"{s['range']} | min@{m.get('day')} H{m.get('hour')}",
            flush=True,
        )
        txt.append("=" * 64)
        txt.append(
            f"10x {lab}  start={EQ0:.2f}  end={s['equity_end']:.2f}  pnl={s['pnl']:.2f}  "
            f"min={s['min_eq']:.2f}  dd={s['max_dd_pct']:.2f}%  days={len(daily)}  {s['range']}"
        )
        txt.append("=" * 64)
        txt.append(f"{'DAY':12s} {'EQ_OPEN':>12s} {'DAY_PNL':>12s} {'EQ_CLOSE':>12s} {'CHG%':>8s}  S SL")
        for r in daily:
            txt.append(
                f"{r['day']:12s} {r['eq_open']:12.2f} {r['day_pnl']:12.2f} "
                f"{r['eq_close']:12.2f} {r['chg_pct']:7.2f}%  {r['n_sess']} {r['n_sl']}"
            )
        txt.append("")

    write_csv(
        OUT_DIR / "daily_equity_10x.csv",
        all_daily,
        ["window", "day", "eq_open", "day_pnl", "eq_close", "chg_pct", "n_sess", "n_sl"],
    )
    (OUT_DIR / "daily_equity_10x.txt").write_text("\n".join(txt), encoding="utf-8")
    (OUT_DIR / "index_10x.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nwrote {OUT_DIR / 'daily_equity_10x.txt'}", flush=True)

    # side-by-side vs 5x summary if present
    idx5 = OUT_DIR / "index.json"
    if idx5.exists():
        j5 = json.loads(idx5.read_text(encoding="utf-8"))
        print("\n=== 5x vs 10x ===", flush=True)
        print(f"{'win':>4} {'5x_end':>12} {'10x_end':>12} {'5x_min':>8} {'10x_min':>8} {'5x_dd':>7} {'10x_dd':>7}", flush=True)
        for lab in ("1m", "3m", "6m", "12m"):
            a = j5["windows"][lab]
            b = index["windows"][lab]
            print(
                f"{lab:>4} {a['equity_end']:12.1f} {b['equity_end']:12.1f} "
                f"{a['min_eq']:8.1f} {b['min_eq']:8.1f} "
                f"{a['max_dd_pct']:7.2f} {b['max_dd_pct']:7.2f}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
