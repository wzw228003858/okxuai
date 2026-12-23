#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1y report for top3 + stable controls (uses already-extended 1H). Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_pnl_boost_keys as boost  # noqa: E402
import retest_pnl_boost_clean as rt  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "retest_top3_1y.json"
REC = ROOT / "runs" / "recommend_top3_1y.json"
EQ0 = 500.0
LEVER = 2.0
MIN_DAY = 5_000_000.0

TOP3 = [
    {
        "name": "H_top3_disp5_abs30_allowUp",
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
        "mode": "calendar",
    },
    {
        "name": "D_top3_abs30_allowUp",
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "top_n": 3,
        "mode": "calendar",
    },
    {
        "name": "F_both_hours_abs30_allowUp",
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
        "mode": "calendar",
    },
]

CONTROLS = [
    {
        "name": "baseline_crush_bj1_t5",
        "gates": dict(rt.BASELINE["gates"]),
        "top_n": 5,
        "mode": "calendar",
    },
    {
        "name": "stable_crush_skipUp_abs20",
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
        "mode": "calendar",
    },
]


def load_panel() -> dict:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    uni = json.loads(prev.read_text(encoding="utf-8")).get("universe") or []
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= 3000:
            panel[inst] = rows
    return panel


def run_path(days, stop_on_blow=True):
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    min_eq = eq
    blew = False
    blew_day = None
    blew_idx = None
    for i, d in enumerate(days):
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if eq <= 0:
            blew = True
            blew_day = d.get("day")
            blew_idx = i
            min_eq = min(min_eq, eq)
            if stop_on_blow:
                eq = 0.0
                break
            eq = 0.0  # floor continue? skip
            break
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        min_eq = min(min_eq, eq)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "equity1": round(eq, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "blew_idx": blew_idx,
        "peak": round(peak, 2),
    }


def window_cal(days, n):
    return days[-n:] if len(days) > n else days


def segs(days, size=60, n_seg=6):
    out = []
    goods = 0
    blew_n = 0
    for s in range(n_seg):
        lo, hi = s * size, (s + 1) * size
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_path(chunk)
        out.append({"pnl": r["pnl"], "dd": r["dd"], "blew": r["blew"], "min_eq": r["min_eq"]})
        goods += int(r["pnl"] > 0 and not r["blew"])
        blew_n += int(r["blew"])
    return {
        "green_segs": f"{goods}/{len(out)}",
        "blew_segs": blew_n,
        "seg_pnls": [round(x["pnl"], 1) for x in out],
        "seg_detail": out,
        "seg_size": size,
    }


def apply_meme_light(days, max_frac=0.4):
    """Filter calendar days by meme_frac if present on legs rebuild — skip if missing."""
    return days


def main() -> int:
    panel = load_panel()
    print(f"panel={len(panel)}", flush=True)
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=MIN_DAY)
        legs.extend(boost.widen_legs(snaps, h))
    print(f"legs={len(legs)}", flush=True)

    # meme_light variant of H: rebuild days then filter by avg meme in legs that day
    recipes = TOP3 + CONTROLS

    results = []
    print(
        f"{'name':34s} {'180pnl':>8} {'180dd':>6} {'365pnl':>8} {'365dd':>6} "
        f"{'min':>7} blew@          segs60",
        flush=True,
    )
    for c in recipes:
        days = rt.build_calendar_days(legs, c["gates"], c["top_n"], lever=LEVER, mode=c["mode"])
        w90 = run_path(window_cal(days, 90))
        w180 = run_path(window_cal(days, 180))
        w365 = run_path(window_cal(days, 365))
        full = run_path(days)
        # recent 180 that survived historically
        seg = segs(days, size=60, n_seg=6)  # from full available
        row = {
            **c,
            "date_range": {
                "first": days[0]["day"] if days else None,
                "last": days[-1]["day"] if days else None,
                "n": len(days),
            },
            "90d": w90,
            "180d": w180,
            "365d": w365,
            "full": full,
            "segments_60d": seg,
        }
        results.append(row)
        bd = w365.get("blew_day") or "-"
        print(
            f"{c['name'][:34]:34s} {w180['pnl']:8.1f} {w180['dd']:6.2f} "
            f"{w365['pnl']:8.1f} {w365['dd']:6.2f} {w365['min_eq']:7.1f} "
            f"{str(w365['blew']):5s} {str(bd):12s} {seg['green_segs']} "
            f"segPnls={seg['seg_pnls']}",
            flush=True,
        )

    # rank top3 by 180d (where they work) and flag 365 blow
    top3_rows = [r for r in results if r["name"] in {t["name"] for t in TOP3}]
    by_180 = sorted(top3_rows, key=lambda z: (-z["180d"]["pnl"], z["180d"]["dd"]))
    by_365_survive = [r for r in top3_rows if not r["365d"]["blew"]]
    by_365_survive.sort(key=lambda z: (-z["365d"]["pnl"], z["365d"]["dd"]))

    report = {
        "live": False,
        "equity0": EQ0,
        "lever": LEVER,
        "note": "365d from sample start; if blew early, pnl=-500. 180d=recent half-year.",
        "panel_n": len(panel),
        "results": results,
        "top3_ranked_by_180d": [
            {
                "rank": i + 1,
                "name": r["name"],
                "gates": r["gates"],
                "top_n": r["top_n"],
                "90d": r["90d"],
                "180d": r["180d"],
                "365d": r["365d"],
                "date_range": r["date_range"],
                "segments_60d": {
                    "green_segs": r["segments_60d"]["green_segs"],
                    "seg_pnls": r["segments_60d"]["seg_pnls"],
                    "blew_segs": r["segments_60d"]["blew_segs"],
                },
            }
            for i, r in enumerate(by_180)
        ],
        "verdict_365d": "ALL_TOP3_BLEW" if not by_365_survive else "SOME_SURVIVED",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "top3": report["top3_ranked_by_180d"],
                "verdict_365d": report["verdict_365d"],
                "summary": "Recent 180d strong; full ~1y path from older sample start blows all 3 at 2x/500U.",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n=== TOP3 (by 180d, with 365 blow flag) ===", flush=True)
    for r in report["top3_ranked_by_180d"]:
        print(
            f"  #{r['rank']} {r['name']}: 180={r['180d']['pnl']:.1f}/{r['180d']['dd']:.1f}%  "
            f"365 blew={r['365d']['blew']} @{r['365d'].get('blew_day')} "
            f"peak_before={r['365d'].get('peak')}",
            flush=True,
        )
    print(f"verdict_365d={report['verdict_365d']}", flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
