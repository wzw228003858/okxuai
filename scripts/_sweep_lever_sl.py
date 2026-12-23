#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep leverage x SL for live-parity board crush; rank return vs drawdown."""
from __future__ import annotations

import json
import math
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
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
OUT = ROOT / "runs" / "bt_flows" / "sweep_lever_sl.json"

LEVERS = [2.0, 3.0, 5.0, 8.0, 10.0]
# None = no price SL (hold to next same-hour only)
SLS = [0.05, 0.08, 0.10, 0.12, 0.15, 0.20, None]
WINDOWS = ((30, "1m"), (90, "3m"), (180, "6m"), (365, "12m"))


def simulate(legs, *, eq0: float, lever: float, sl: float | None) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_sl = n_sess = wins = 0
    blew = False
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq <= 0:
            blew = True
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            if sl is None:
                # eod only
                m = d.leg_metrics(x["o"], x["h"], x["l"], x["c"], "sell")
                ret, reason = m["eod"], "eod"
            else:
                ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", sl)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100)
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    ret_pct = (eq - eq0) / eq0 * 100 if eq0 else 0
    dd = max_dd
    # Calmar-like; floor dd so zero-dd doesn't explode
    calmar = ret_pct / max(dd, 5.0)
    # risk-adjusted: reward log(1+ret) penalize dd
    # use log1p of end/eq0 for stability on huge compounds
    growth = math.log(max(eq, 1.0) / eq0)
    score = growth / max(dd / 100.0, 0.05)
    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round(ret_pct, 2),
        "dd": round(dd, 2),
        "min_eq": round(min_eq, 2),
        "n_sessions": n_sess,
        "n_sl": n_sl,
        "sl_rate": round(100 * n_sl / max(1, sum(len(v) for v in by_ts.values())), 1),
        "win_sess_pct": round(100 * wins / n_sess, 1) if n_sess else 0,
        "blew": blew,
        "calmar": round(calmar, 3),
        "score": round(score, 3),
        "growth": round(growth, 4),
    }


def window_legs(legs, n_days: int, all_days: list[str]):
    keep = set(all_days[-n_days:] if len(all_days) > n_days else all_days)
    return [x for x in legs if x["day"] in keep]


def sl_label(sl: float | None) -> str:
    return "none" if sl is None else f"{sl * 100:.0f}%"


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    all_days = sorted({x["day"] for x in legs})
    print(f"legs={len(legs)} days={len(all_days)}", flush=True)

    rows = []
    for lever in LEVERS:
        for sl in SLS:
            cell = {"lever": lever, "sl": sl_label(sl), "sl_raw": sl, "windows": {}}
            for n, lab in WINDOWS:
                wlegs = window_legs(legs, n, all_days)
                cell["windows"][lab] = simulate(wlegs, eq0=EQ0, lever=lever, sl=sl)
            # composite: prefer robust across 1m+3m+6m, heavily penalize 12m wipe
            w = cell["windows"]
            # geometric-ish mean of growth/dd scores on 1m,3m; 6m optional
            scores = [w["1m"]["score"], w["3m"]["score"], w["6m"]["score"]]
            # if any blew to <50 on short windows, crush score
            if w["1m"]["equity_end"] < 100 or w["3m"]["blew"]:
                composite = -999
            else:
                # harmonic-like: average score, but 12m survival bonus/penalty
                composite = sum(scores) / len(scores)
                if w["12m"]["equity_end"] < 100 or w["12m"]["blew"]:
                    composite -= 30  # wipe penalty
                elif w["12m"]["ret_pct"] > 0:
                    composite += min(w["12m"]["score"], 20) * 0.25
                # prefer lower average dd
                avg_dd = (w["1m"]["dd"] + w["3m"]["dd"] + w["6m"]["dd"]) / 3
                cell["avg_dd_1_3_6"] = round(avg_dd, 2)
                cell["avg_calmar_1_3_6"] = round(
                    (w["1m"]["calmar"] + w["3m"]["calmar"] + w["6m"]["calmar"]) / 3, 3
                )
            cell["composite"] = round(composite, 3)
            rows.append(cell)
            print(
                f"{lever:4.0f}x SL={sl_label(sl):4s} | "
                f"1m end={w['1m']['equity_end']:9.1f} dd={w['1m']['dd']:5.1f} | "
                f"3m end={w['3m']['equity_end']:11.1f} dd={w['3m']['dd']:5.1f} | "
                f"6m end={w['6m']['equity_end']:11.1f} dd={w['6m']['dd']:5.1f} | "
                f"12m end={w['12m']['equity_end']:9.1f} dd={w['12m']['dd']:5.1f} | "
                f"comp={cell['composite']:7.2f}",
                flush=True,
            )

    # rankings
    ranked = sorted(rows, key=lambda r: r["composite"], reverse=True)

    # also: best by avg calmar among those with 12m end>=200
    survivors = [r for r in rows if r["windows"]["12m"]["equity_end"] >= 200]
    survivors_calmar = sorted(
        survivors, key=lambda r: r.get("avg_calmar_1_3_6", -999), reverse=True
    )

    # best low-dd among decent 3m return (>100%)
    decent = [
        r
        for r in rows
        if r["windows"]["3m"]["ret_pct"] >= 100 and r["windows"]["1m"]["equity_end"] >= 400
    ]
    low_dd = sorted(
        decent, key=lambda r: (r.get("avg_dd_1_3_6", 999), -r["windows"]["3m"]["ret_pct"])
    )

    # Pareto-ish: print top 10 composite
    print("\n=== TOP by composite (growth/dd, 12m wipe penalized) ===", flush=True)
    print(
        f"{'rank':>4} {'lev':>4} {'SL':>4} {'comp':>7} {'avgDD':>6} "
        f"{'1m_end':>9} {'1m_dd':>6} {'3m_end':>11} {'3m_dd':>6} "
        f"{'6m_end':>11} {'12m_end':>9}",
        flush=True,
    )
    for i, r in enumerate(ranked[:12], 1):
        w = r["windows"]
        print(
            f"{i:4d} {r['lever']:4.0f} {r['sl']:>4} {r['composite']:7.2f} "
            f"{r.get('avg_dd_1_3_6', 0):6.1f} "
            f"{w['1m']['equity_end']:9.1f} {w['1m']['dd']:6.1f} "
            f"{w['3m']['equity_end']:11.1f} {w['3m']['dd']:6.1f} "
            f"{w['6m']['equity_end']:11.1f} {w['12m']['equity_end']:9.1f}",
            flush=True,
        )

    print("\n=== Best among 12m survivors (end>=200), by avg Calmar 1/3/6m ===", flush=True)
    if not survivors_calmar:
        print("  (none survived 12m with end>=200)", flush=True)
    for i, r in enumerate(survivors_calmar[:8], 1):
        w = r["windows"]
        print(
            f"{i:4d} {r['lever']:.0f}x SL={r['sl']} avgCalmar={r.get('avg_calmar_1_3_6')} "
            f"avgDD={r.get('avg_dd_1_3_6')} "
            f"1m={w['1m']['equity_end']}/{w['1m']['dd']}% "
            f"3m={w['3m']['equity_end']}/{w['3m']['dd']}% "
            f"12m={w['12m']['equity_end']}/{w['12m']['dd']}%",
            flush=True,
        )

    print("\n=== Lowest avg DD among 3m ret>=100% & 1m end>=400 ===", flush=True)
    for i, r in enumerate(low_dd[:8], 1):
        w = r["windows"]
        print(
            f"{i:4d} {r['lever']:.0f}x SL={r['sl']} avgDD={r.get('avg_dd_1_3_6')} "
            f"1m={w['1m']['equity_end']}/{w['1m']['dd']}% "
            f"3m={w['3m']['ret_pct']}%/{w['3m']['dd']}% "
            f"6m={w['6m']['ret_pct']}%/{w['6m']['dd']}% "
            f"12m={w['12m']['equity_end']}",
            flush=True,
        )

    # pick recommendation
    pick = ranked[0]
    robust = survivors_calmar[0] if survivors_calmar else None
    lowdd_pick = low_dd[0] if low_dd else None

    report = {
        "eq0": EQ0,
        "sizing": "equity*0.95/2 / n_legs",
        "levers": LEVERS,
        "sls": [sl_label(s) for s in SLS],
        "rows": rows,
        "top_composite": [
            {
                "lever": r["lever"],
                "sl": r["sl"],
                "composite": r["composite"],
                "avg_dd": r.get("avg_dd_1_3_6"),
                "windows": r["windows"],
            }
            for r in ranked[:10]
        ],
        "recommend": {
            "best_composite": {"lever": pick["lever"], "sl": pick["sl"], "composite": pick["composite"]},
            "best_12m_survivor_calmar": (
                {"lever": robust["lever"], "sl": robust["sl"], "avg_calmar": robust.get("avg_calmar_1_3_6")}
                if robust
                else None
            ),
            "lowest_dd_with_decent_ret": (
                {"lever": lowdd_pick["lever"], "sl": lowdd_pick["sl"], "avg_dd": lowdd_pick.get("avg_dd_1_3_6")}
                if lowdd_pick
                else None
            ),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRECOMMEND composite: {pick['lever']}x SL={pick['sl']}", flush=True)
    if robust:
        print(
            f"RECOMMEND robust(12m alive): {robust['lever']}x SL={robust['sl']} "
            f"avgCalmar={robust.get('avg_calmar_1_3_6')}",
            flush=True,
        )
    if lowdd_pick:
        print(
            f"RECOMMEND low-DD: {lowdd_pick['lever']}x SL={lowdd_pick['sl']} "
            f"avgDD={lowdd_pick.get('avg_dd_1_3_6')}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
