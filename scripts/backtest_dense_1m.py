#!/usr/bin/env python3
"""
Ultra-short HIGH-DENSITY 1m grid sweep.
Goal: profitable configs with maximum fill density (orders/hour).
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.backtest import run_neutral_grid, slice_last_months  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def _brief(r: dict) -> dict:
    hours = max(r.get("hours") or 1, 1)
    fills_per_hour = r["fills"] / hours
    return {
        "params": r["params"],
        "ret_pct": round(r["ret_pct"], 4),
        "max_dd_pct": round(r["max_dd_pct"], 4),
        "score": round(r.get("score", 0), 4),
        "fills": r["fills"],
        "fills_per_hour": round(fills_per_hour, 2),
        "breakouts": r["breakouts"],
        "equity1": round(r["equity1"], 4),
        "density_score": round(r["ret_pct"] * (fills_per_hour**0.5), 4),
    }


def sweep(days: float = 14.0, force: bool = False):
    months = days / 30.0
    print(f"[fetch] XAU 1m ~{days}d ...")
    candles = load_or_fetch("XAU-USDT-SWAP", "1m", months=months, force=force)
    print(f"[fetch] n={len(candles)}")

    # High-density focused grid
    lookbacks = [15, 30, 60, 120, 240]  # 15m→4h
    bands = [0.7, 0.85, 0.95, 1.05]
    grids = [40, 60, 80, 100]  # dense
    levers = [1, 2, 3]
    sls = [0.05, 0.1]

    combos = list(itertools.product(lookbacks, bands, grids, levers, sls))
    # calendar windows in days for ultra-short
    windows_days = [3, 7, 14]
    if days >= 28:
        windows_days.append(30)

    print(f"[dense:1m] combos={len(combos)} windows_days={windows_days}")
    by_window: dict[str, list[dict]] = {}
    t0 = time.time()

    for d in windows_days:
        wname = f"{d}d"
        sliced = slice_last_months(candles, d / 30.0)
        rows = []
        for lb, band, gn, lev, sl in combos:
            if len(sliced) < lb + 60:
                continue
            try:
                res = run_neutral_grid(
                    sliced,
                    lookback_bars=lb,
                    range_band=band,
                    grid_num=gn,
                    lever=float(lev),
                    margin=100.0,
                    sl_ratio=sl,
                    rebalance_bars=lb,
                    bar_minutes=1,
                )
            except Exception:
                continue
            item = asdict(res)
            item["window"] = wname
            item["score"] = res.score()
            hours = max(res.hours, 1)
            item["fills_per_hour"] = res.fills / hours
            # prefer profit * sqrt(density)
            item["density_score"] = res.ret_pct * (item["fills_per_hour"] ** 0.5)
            rows.append(item)
        by_window[wname] = rows
        print(f"[dense:1m] {wname}: bars={len(sliced)} tested={len(rows)}")

    summary: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bar": "1m",
        "style": "ultra_short_high_density",
        "days_fetched": days,
        "n_candles": len(candles),
        "windows": {},
    }

    for wname, rows in by_window.items():
        if not rows:
            summary["windows"][wname] = {"error": "no results"}
            continue
        profitable = [r for r in rows if r["ret_pct"] > 0]
        pool = profitable if profitable else rows
        best_ret = max(rows, key=lambda r: r["ret_pct"])
        best_dense_profit = max(pool, key=lambda r: r["density_score"])
        best_fills = max(pool, key=lambda r: r["fills_per_hour"])
        best_score = max(pool, key=lambda r: r["score"])
        summary["windows"][wname] = {
            "n": len(rows),
            "n_profitable": len(profitable),
            "best_return": _brief(best_ret),
            "best_density_among_profit": _brief(best_dense_profit),
            "highest_fills_among_profit": _brief(best_fills),
            "best_ret_over_dd_among_profit": _brief(best_score),
            "top5_density_score": [
                _brief(x)
                for x in sorted(pool, key=lambda r: r["density_score"], reverse=True)[:5]
            ],
        }

    # Cross-window: only params profitable in ALL active windows, max avg density_score
    active = [w for w, rows in by_window.items() if rows]
    key_fn = lambda r: (
        r["params"]["lookback_bars"],
        r["params"]["range_band"],
        r["params"]["grid_num"],
        r["params"]["lever"],
        r["params"]["sl_ratio"],
    )
    agg: dict = {}
    for rows in by_window.values():
        for r in rows:
            k = key_fn(r)
            a = agg.setdefault(
                k,
                {"rets": [], "dds": [], "fph": [], "ds": [], "n": 0},
            )
            a["rets"].append(r["ret_pct"])
            a["dds"].append(r["max_dd_pct"])
            a["fph"].append(r["fills_per_hour"])
            a["ds"].append(r["density_score"])
            a["n"] += 1

    label = {15: "15m", 30: "30m", 60: "1h", 120: "2h", 240: "4h"}
    robust = []
    for k, a in agg.items():
        if a["n"] < len(active):
            continue
        if min(a["rets"]) <= 0:
            continue  # must be profitable in every window
        robust.append(
            {
                "params": {
                    "lookback_bars": k[0],
                    "lookback_label": label.get(k[0], str(k[0])),
                    "range_band": k[1],
                    "grid_num": k[2],
                    "lever": k[3],
                    "sl_ratio": k[4],
                },
                "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                "avg_fills_per_hour": sum(a["fph"]) / len(a["fph"]),
                "avg_density_score": sum(a["ds"]) / len(a["ds"]),
                "min_ret_pct": min(a["rets"]),
                "windows": a["n"],
            }
        )

    robust_dense = sorted(robust, key=lambda x: x["avg_density_score"], reverse=True)[:15]
    robust_fills = sorted(robust, key=lambda x: x["avg_fills_per_hour"], reverse=True)[:10]

    # If none profitable in all windows, fallback: profitable in majority
    if not robust_dense:
        fallback = []
        for k, a in agg.items():
            pos = sum(1 for x in a["rets"] if x > 0)
            if pos < max(1, len(active) - 1):
                continue
            fallback.append(
                {
                    "params": {
                        "lookback_bars": k[0],
                        "lookback_label": label.get(k[0], str(k[0])),
                        "range_band": k[1],
                        "grid_num": k[2],
                        "lever": k[3],
                        "sl_ratio": k[4],
                    },
                    "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                    "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                    "avg_fills_per_hour": sum(a["fph"]) / len(a["fph"]),
                    "avg_density_score": sum(a["ds"]) / len(a["ds"]),
                    "min_ret_pct": min(a["rets"]),
                    "windows_profitable": pos,
                    "windows": a["n"],
                }
            )
        robust_dense = sorted(fallback, key=lambda x: x["avg_density_score"], reverse=True)[:15]
        robust_fills = sorted(fallback, key=lambda x: x["avg_fills_per_hour"], reverse=True)[:10]

    pick = robust_dense[0] if robust_dense else None
    summary["cross_window"] = {
        "active_windows": active,
        "filter": "profitable_all_windows_then_max_density_score",
        "top_dense_profitable": robust_dense,
        "top_fills_profitable": robust_fills,
        "recommendation_run_this": pick,
    }

    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / "backtest_1m_dense_summary.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (RUNS / "backtest_1m_dense_full.json").write_text(
        json.dumps(by_window, ensure_ascii=False), encoding="utf-8"
    )
    if pick:
        (RUNS / "recommend_1m_dense.json").write_text(json.dumps(pick, indent=2), encoding="utf-8")

    print(f"[ok] {out} elapsed={time.time()-t0:.1f}s")
    print("=== RUN THIS (profit + max density) ===")
    print(json.dumps(pick, indent=2))
    for w, b in summary["windows"].items():
        x = b.get("best_density_among_profit")
        if x:
            print(
                f"{w}: ret={x['ret_pct']}% fph={x['fills_per_hour']} "
                f"g={x['params']['grid_num']} lb={x['params']['lookback_bars']} lev={x['params']['lever']}"
            )
    return summary


if __name__ == "__main__":
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 14.0
    force = "--force" in sys.argv
    sweep(days=days, force=force)
