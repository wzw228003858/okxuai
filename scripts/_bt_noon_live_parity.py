#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-parity board crush at BJ H12+H13 (same rules as prod, noon board)."""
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
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
HOURS = (12, 13)
OUT_DIR = ROOT / "runs" / "bt_flows"


def simulate(legs):
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    min_at = None
    n_sl = wins = 0
    sessions = []
    blew = False
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq <= 0:
            blew = True
            break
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
            blew = True
            eq = 0.0
            break
    return {
        "summary": {
            "hours": list(HOURS),
            "lever": LEVER,
            "sl": SL,
            "sizing": "equity*0.95/2 / n_legs",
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
            "blew": blew,
            "range": f"{sessions[0]['day']}->{sessions[-1]['day']}" if sessions else "-",
        },
        "sessions": sessions,
    }


def daily(sessions):
    by_day = OrderedDict()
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


def write_csv(path, rows):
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
    legs = []
    for h in HOURS:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    days = sorted({x["day"] for x in legs})
    print(f"H12+13 legs={len(legs)} days={len(days)} {days[0]}->{days[-1]}", flush=True)

    # also midnight baseline same windows for compare
    night = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        night.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    night_days = sorted({x["day"] for x in night})

    report = {
        "name": "live_parity_noon_H12_13",
        "parity": {
            "hours": list(HOURS),
            "lever": LEVER,
            "sl": SL,
            "sizing": "equity*0.95/2 / n_legs",
            "pick": "raw_top3_then_filter",
            "gates": la.GATES,
        },
        "windows": {},
        "vs_night_H00_01": {},
    }
    txt = [
        "现网规则 · 中午板 H12+H13 · 5x · SL10% · equity*0.95/2",
        f"legs={len(legs)} days={len(days)} {days[0]}->{days[-1]}",
        "",
    ]

    print(
        f"{'win':>4} {'end':>12} {'pnl':>12} {'ret%':>9} {'min':>8} {'dd%':>7} "
        f"{'sess':>5} {'sl':>4} {'sl%':>5} {'winS%':>6} | night_end",
        flush=True,
    )
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "12m")):
        keep = set(days[-n:] if len(days) > n else days)
        wlegs = [x for x in legs if x["day"] in keep]
        flow = simulate(wlegs)
        s = flow["summary"]
        drows = daily(flow["sessions"])
        write_csv(OUT_DIR / f"daily_equity_noon5x_{lab}.csv", drows)
        write_csv(OUT_DIR / f"flow_noon5x_{lab}_sessions.csv", flow["sessions"])
        report["windows"][lab] = {**s, "daily_n": len(drows)}

        # night compare on its own last-N days
        nkeep = set(night_days[-n:] if len(night_days) > n else night_days)
        nflow = simulate([x for x in night if x["day"] in nkeep])
        ns = nflow["summary"]
        report["vs_night_H00_01"][lab] = {
            "noon_end": s["equity_end"],
            "noon_ret": s["ret_pct"],
            "noon_dd": s["max_dd_pct"],
            "night_end": ns["equity_end"],
            "night_ret": ns["ret_pct"],
            "night_dd": ns["max_dd_pct"],
        }

        print(
            f"{lab:>4} {s['equity_end']:12.1f} {s['pnl']:12.1f} {s['ret_pct']:9.1f} "
            f"{s['min_eq']:8.1f} {s['max_dd_pct']:7.2f} {s['n_sessions']:5d} {s['n_sl']:4d} "
            f"{s['sl_rate_pct']:5.1f} {s['win_sess_pct']:6.1f} | {ns['equity_end']:.1f}",
            flush=True,
        )
        txt.append("=" * 64)
        txt.append(
            f"{lab}  end={s['equity_end']} pnl={s['pnl']} ret={s['ret_pct']}% "
            f"min={s['min_eq']} dd={s['max_dd_pct']}% sess={s['n_sessions']} "
            f"legs={s['n_legs']} sl={s['n_sl']}({s['sl_rate_pct']}%) "
            f"winS={s['win_sess_pct']}% {s['range']}"
        )
        txt.append(
            f"  vs night H00+01: end={ns['equity_end']} ret={ns['ret_pct']}% dd={ns['max_dd_pct']}%"
        )
        txt.append("=" * 64)
        txt.append(f"{'DAY':12s} {'EQ_OPEN':>12s} {'DAY_PNL':>12s} {'EQ_CLOSE':>12s} {'CHG%':>8s}  S SL")
        for r in drows:
            txt.append(
                f"{r['day']:12s} {r['eq_open']:12.2f} {r['day_pnl']:12.2f} "
                f"{r['eq_close']:12.2f} {r['chg_pct']:7.2f}%  {r['n_sess']} {r['n_sl']}"
            )
        txt.append("")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "noon_live_parity_5x.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_DIR / "daily_equity_noon5x_1m3m6m12m.txt").write_text("\n".join(txt), encoding="utf-8")
    print(f"\nwrote {OUT_DIR / 'noon_live_parity_5x.json'}", flush=True)
    print(f"wrote {OUT_DIR / 'daily_equity_noon5x_1m3m6m12m.txt'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
