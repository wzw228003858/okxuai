#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fair clean retest of PnL-boost keys (calendar-day windows). Backtest only."""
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
import diagnose_board_edge as diag  # noqa: E402
import mine_free_board_trades as mine  # noqa: E402
import mine_pnl_boost_keys as boost  # noqa: E402

OUT = ROOT / "runs" / "retest_pnl_boost_clean.json"
REC = ROOT / "runs" / "recommend_pnl_boost_clean.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FEE = 0.0005
LEVER = 2.0
MIN_DAY = 5_000_000.0

BASELINE = {
    "name": "baseline_crush_bj1_t5",
    "gates": {
        "kinds_allow": ["crush_short_lose"],
        "bj_hour_allow": [1],
        "min_disp": 0.08,
        "min_vol": 20e6,
        "min_abs_ret": 0.03,
        "max_abs_ret": 0.20,
        "skip_btc_up": True,
    },
    "top_n": 5,
}

CANDIDATES = [
    BASELINE,
    {
        "name": "A_top3_same_gates",
        "gates": {**BASELINE["gates"], "max_abs_ret": 0.20},
        "top_n": 3,
    },
    {
        "name": "B_top3_allow_btc_up",
        "gates": {**BASELINE["gates"], "skip_btc_up": False},
        "top_n": 3,
    },
    {
        "name": "C_top3_abs_to_30",
        "gates": {**BASELINE["gates"], "max_abs_ret": 0.30},
        "top_n": 3,
    },
    {
        "name": "D_top3_abs30_allowUp",
        "gates": {**BASELINE["gates"], "max_abs_ret": 0.30, "skip_btc_up": False},
        "top_n": 3,
    },
    {
        "name": "E_top1_abs30_allowUp",
        "gates": {**BASELINE["gates"], "max_abs_ret": 0.30, "skip_btc_up": False},
        "top_n": 1,
    },
    {
        "name": "F_top3_both_hours_abs30_allowUp",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [0, 1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
    },
    {
        "name": "G_top3_bj1_abs30_allowUp_vol10",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 10e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
    },
    {
        "name": "H_top3_bj1_disp5_abs30_allowUp",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.05,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
    },
    {
        "name": "I_top3_bj1_abs12_30_allowUp",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.12,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
    },
    {
        "name": "J_top3_bj1_abs8_30_allowUp",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.08,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
    },
    {
        "name": "K_top5_abs30_allowUp",
        "gates": {**BASELINE["gates"], "max_abs_ret": 0.30, "skip_btc_up": False},
        "top_n": 5,
    },
    {
        "name": "L_top3_both_hours_session_split",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [0, 1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
        "mode": "session",  # each hour separate equity step (more trades)
    },
    {
        "name": "M_top1_bj1_abs12_30",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.12,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 1,
    },
    {
        "name": "N_top3_wed_thu_only_boost",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
            "weekday_allow": [2, 3],  # Wed Thu
        },
        "top_n": 3,
    },
]


def pass_gate(x: dict, gates: dict) -> bool:
    if not boost.pass_gate_ext(x, gates):
        return False
    if gates.get("weekday_allow") is not None and x["weekday"] not in gates["weekday_allow"]:
        return False
    return True


def build_calendar_days(legs, gates, top_n, lever=LEVER, mode="calendar"):
    """mode=calendar: sum all sessions that calendar day into one pnl.
    mode=session: one equity step per (ts) session.
    """
    xs = [x for x in legs if x["top_n"] == top_n and pass_gate(x, gates)]
    if mode == "session":
        by_key: dict = defaultdict(list)
        for x in xs:
            by_key[x["ts"]].append(x)
        keys = sorted(by_key)
        out = []
        for ts in keys:
            grp = by_key[ts]
            margin = EQ0 / max(len(grp), 1)
            pnl = sum(margin * lever * x["fwd_ret"] - margin * lever * FEE * 2 for x in grp)
            dt = datetime.fromtimestamp(ts / 1000, tz=BJ)
            out.append(
                {
                    "ts": ts,
                    "day": dt.strftime("%Y-%m-%d"),
                    "day_pnl": pnl,
                    "weekday": dt.weekday(),
                    "n_legs": len(grp),
                    "n_sessions": 1,
                }
            )
        return out

    # calendar: group by day string, within day by session then sum
    by_day: dict[str, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for x in xs:
        by_day[x["day"]][x["ts"]].append(x)
    out = []
    for day in sorted(by_day):
        sess = by_day[day]
        day_pnl = 0.0
        n_legs = 0
        for ts, grp in sess.items():
            margin = EQ0 / max(len(grp), 1)
            day_pnl += sum(margin * lever * x["fwd_ret"] - margin * lever * FEE * 2 for x in grp)
            n_legs += len(grp)
        # use last ts of day for ordering
        ts = max(sess)
        dt = datetime.fromtimestamp(ts / 1000, tz=BJ)
        out.append(
            {
                "ts": ts,
                "day": day,
                "day_pnl": day_pnl,
                "weekday": dt.weekday(),
                "n_legs": n_legs,
                "n_sessions": len(sess),
            }
        )
    return out


def window_by_calendar(days, n_cal_days: int):
    if not days:
        return []
    # last n unique calendar days
    return days[-n_cal_days:] if len(days) > n_cal_days else days


def run_days(days):
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    for d in days:
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "equity1": round(eq, 2),
        "avg_sessions": round(sum(d.get("n_sessions", 1) for d in days) / n, 2) if n else 0,
    }


def segs(days, n_seg=3):
    out = []
    goods = 0
    for s in range(n_seg):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_days(chunk)
        out.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": [round(x, 1) for x in out]}


def eval_recipe(days):
    windows = {f"{d}d": run_days(window_by_calendar(days, d)) for d in (30, 60, 90, 180)}
    return {
        "windows": windows,
        "segments": segs(days),
        "full": run_days(days),
        "n_calendar_days": len(days),
        "green_long": windows["60d"]["pnl"] > 0 and windows["180d"]["pnl"] > 0,
    }


def main() -> int:
    mine.LEVER = LEVER
    panel = diag.load_panel()
    legs = []
    for hour in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=hour, min_day_vol=MIN_DAY)
        legs.extend(boost.widen_legs(snaps, hour))
    print(f"legs={len(legs)} lever={LEVER}", flush=True)

    results = []
    base180 = None
    print(
        f"{'name':40s} {'30':>10} {'60':>10} {'90':>10} {'180pnl':>8} {'180dd':>6} "
        f"{'win':>5} {'n':>4} segs  Δpnl  Δdd",
        flush=True,
    )
    for c in CANDIDATES:
        mode = c.get("mode", "calendar")
        days = build_calendar_days(legs, c["gates"], c["top_n"], LEVER, mode=mode)
        ev = eval_recipe(days)
        w = ev["windows"]
        if c["name"].startswith("baseline"):
            base180 = w["180d"]
        dp = round(w["180d"]["pnl"] - base180["pnl"], 2) if base180 else 0.0
        dd = round(w["180d"]["dd"] - base180["dd"], 2) if base180 else 0.0
        row = {
            **c,
            **ev,
            "Δpnl": dp,
            "Δdd": dd,
            "mode": mode,
        }
        results.append(row)
        print(
            f"{c['name'][:40]:40s} "
            f"{w['30d']['pnl']:7.1f}/{w['30d']['dd']:4.1f} "
            f"{w['60d']['pnl']:7.1f}/{w['60d']['dd']:4.1f} "
            f"{w['90d']['pnl']:7.1f}/{w['90d']['dd']:4.1f} "
            f"{w['180d']['pnl']:8.1f} {w['180d']['dd']:6.2f} "
            f"{w['180d']['win']:5.1f} {ev['n_calendar_days']:4d} "
            f"{ev['segments']['green_segs']} {dp:+7.1f} {dd:+6.2f}",
            flush=True,
        )

    boosters = [r for r in results if r["Δpnl"] > 0 and r["green_long"]]
    boosters.sort(key=lambda z: (-z["windows"]["180d"]["pnl"], z["windows"]["180d"]["dd"]))
    # prefer dd not crazy
    stable = [r for r in boosters if r["windows"]["180d"]["dd"] <= 45 and r["segments"]["green_segs"].startswith("3")]
    best = (stable or boosters or results)[0]

    report = {
        "live": False,
        "note": "calendar-day windows; both-hours summed per day unless mode=session",
        "equity0": EQ0,
        "lever": LEVER,
        "baseline_180": base180,
        "results": [
            {
                "name": r["name"],
                "gates": r["gates"],
                "top_n": r["top_n"],
                "mode": r["mode"],
                "windows": r["windows"],
                "segments": r["segments"],
                "full": r["full"],
                "Δpnl": r["Δpnl"],
                "Δdd": r["Δdd"],
                "n_calendar_days": r["n_calendar_days"],
            }
            for r in results
        ],
        "top_boosters": [
            {
                "name": r["name"],
                "gates": r["gates"],
                "top_n": r["top_n"],
                "windows": r["windows"],
                "segments": r["segments"],
                "Δpnl": r["Δpnl"],
                "Δdd": r["Δdd"],
            }
            for r in boosters[:8]
        ],
        "recommend": {
            "name": best["name"],
            "gates": best["gates"],
            "top_n": best["top_n"],
            "mode": best["mode"],
            "windows": best["windows"],
            "segments": best["segments"],
            "Δpnl": best["Δpnl"],
            "Δdd": best["Δdd"],
            "vs_baseline_180": {"base": base180, "cand": best["windows"]["180d"]},
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(json.dumps(report["recommend"], ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== RECOMMEND ===", flush=True)
    print(json.dumps(report["recommend"], ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
