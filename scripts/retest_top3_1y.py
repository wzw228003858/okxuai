#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch ~1y 1H, retest 3 best crush recipes on calendar-year window. Backtest only."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_pnl_boost_keys as boost  # noqa: E402
import retest_pnl_boost_clean as rt  # noqa: E402
from okxuai.history import extend_stored_candles, load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "retest_top3_1y.json"
REC = ROOT / "runs" / "recommend_top3_1y.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 2.0
MIN_DAY = 5_000_000.0
TARGET_DAYS = 400.0  # fetch buffer beyond 365

# 3 optimal from prior fair calendar boost search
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


def universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    uni = []
    if prev.exists():
        uni = json.loads(prev.read_text(encoding="utf-8")).get("universe") or []
    if not uni:
        # fallback: any stored 1H
        for p in (ROOT / "data" / "candles").glob("*_1H.json"):
            name = p.name.replace("_1H.json", "").replace("_", "-")
            if name.endswith("-SWAP") or "USDT" in name:
                uni.append(name if name.endswith("SWAP") else name)
    # normalize
    out = []
    for u in uni:
        if u not in out:
            out.append(u)
    return out


def ensure_year_panel(max_names: int = 40) -> dict[str, list[list[str]]]:
    uni = universe()
    print(f"extend 1H target_days={TARGET_DAYS} universe={len(uni)}", flush=True)
    panel = {}
    need = int(365 * 24)
    for i, inst in enumerate(uni):
        print(f"[{i+1}/{len(uni)}] {inst}", flush=True)
        try:
            rows = extend_stored_candles(inst, "1H", target_days=TARGET_DAYS, pause=0.08)
        except Exception as e:
            print(f"  extend fail: {e}", flush=True)
            rows = load_stored_candles(inst, "1H")
        if len(rows) < 3000:
            print(f"  skip short 1H={len(rows)}", flush=True)
            continue
        panel[inst] = rows
        span_d = (int(rows[-1][0]) - int(rows[0][0])) / 86400000
        print(f"  ok 1H={len(rows)} span≈{span_d:.0f}d", flush=True)
        if len(panel) >= max_names:
            break
        time.sleep(0.05)
    return panel


def run_path(days: list[dict]) -> dict:
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    min_eq = eq
    blew = False
    for d in days:
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if eq <= 0:
            blew = True
            min_eq = min(min_eq, eq)
            eq = 0.0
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
    }


def window_cal(days, n):
    return days[-n:] if len(days) > n else days


def segs(days, size=60, n_seg=6):
    out = []
    goods = 0
    for s in range(n_seg):
        lo, hi = s * size, (s + 1) * size
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_path(chunk)
        out.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": [round(x, 1) for x in out], "seg_size": size}


def main() -> int:
    panel = ensure_year_panel()
    if len(panel) < 8:
        print("panel too small", flush=True)
        return 1

    # span check
    spans = []
    for inst, rows in panel.items():
        spans.append((int(rows[-1][0]) - int(rows[0][0])) / 86400000)
    print(f"panel={len(panel)} median_span≈{sorted(spans)[len(spans)//2]:.0f}d", flush=True)

    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=MIN_DAY)
        legs.extend(boost.widen_legs(snaps, h))
    print(f"legs={len(legs)} lever={LEVER}", flush=True)

    # also baseline for reference
    recipes = [
        {
            "name": "baseline_crush_bj1_t5",
            "gates": dict(rt.BASELINE["gates"]),
            "top_n": 5,
            "mode": "calendar",
        },
        *TOP3,
    ]

    results = []
    print(
        f"{'name':34s} {'90':>10} {'180':>10} {'365pnl':>8} {'365dd':>6} "
        f"{'min':>7} blew win  n  segs60",
        flush=True,
    )
    for c in recipes:
        days = rt.build_calendar_days(legs, c["gates"], c["top_n"], lever=LEVER, mode=c["mode"])
        # date range
        if days:
            d0, d1 = days[0]["day"], days[-1]["day"]
        else:
            d0 = d1 = None
        w90 = run_path(window_cal(days, 90))
        w180 = run_path(window_cal(days, 180))
        w365 = run_path(window_cal(days, 365))
        full = run_path(days)
        seg = segs(window_cal(days, 365), size=60, n_seg=6)
        row = {
            **c,
            "date_range": {"first": d0, "last": d1, "n_calendar_days": len(days)},
            "90d": w90,
            "180d": w180,
            "365d": w365,
            "full": full,
            "segments_60d": seg,
        }
        results.append(row)
        print(
            f"{c['name'][:34]:34s} "
            f"{w90['pnl']:7.1f}/{w90['dd']:4.1f} "
            f"{w180['pnl']:7.1f}/{w180['dd']:4.1f} "
            f"{w365['pnl']:8.1f} {w365['dd']:6.2f} "
            f"{w365['min_eq']:7.1f} {str(w365['blew']):5s} "
            f"{w365['win']:5.1f} {len(days):3d} {seg['green_segs']}",
            flush=True,
        )

    # rank top3 only (exclude baseline) by 365 pnl among non-blow
    ranked = [r for r in results if not r["name"].startswith("baseline") and not r["365d"]["blew"]]
    ranked.sort(key=lambda z: (-z["365d"]["pnl"], z["365d"]["dd"]))

    report = {
        "live": False,
        "equity0": EQ0,
        "lever": LEVER,
        "min_day_vol": MIN_DAY,
        "panel_n": len(panel),
        "panel_insts": list(panel.keys()),
        "n_legs": len(legs),
        "top3_defs": TOP3,
        "results": results,
        "ranked_top3_by_365": [
            {
                "name": r["name"],
                "gates": r["gates"],
                "top_n": r["top_n"],
                "365d": r["365d"],
                "180d": r["180d"],
                "90d": r["90d"],
                "segments_60d": r["segments_60d"],
                "date_range": r["date_range"],
            }
            for r in ranked
        ],
        "recommend": ranked[0] if ranked else None,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if ranked:
        REC.write_text(
            json.dumps(
                {
                    "top3": [
                        {
                            "rank": i + 1,
                            "name": r["name"],
                            "gates": r["gates"],
                            "top_n": r["top_n"],
                            "365d": r["365d"],
                            "segments_60d": r["segments_60d"],
                            "date_range": r["date_range"],
                        }
                        for i, r in enumerate(ranked[:3])
                    ]
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print("\n=== TOP3 @365d ===", flush=True)
    print(json.dumps(report.get("ranked_top3_by_365", [])[:3], ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
