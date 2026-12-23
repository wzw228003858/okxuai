#!/usr/bin/env python3
"""Sweep XAU neutral grid params over 1/3/6/12 month windows."""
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
WINDOWS = [1, 3, 6, 12]


def sweep():
    print("[fetch] loading XAU 1H candles (~14m)...")
    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    print(f"[fetch] n={len(candles)} start={candles[0][0]} end={candles[-1][0]}")

    lookbacks = [24 * 7, 24 * 14, 24 * 30]  # 7d / 14d / 30d
    bands = [0.8, 0.9, 1.0, 1.1]
    grids = [10, 20, 30, 40]
    levers = [1, 2, 3]
    sls = [0.05, 0.1, 0.15]

    combos = list(itertools.product(lookbacks, bands, grids, levers, sls))
    print(f"[sweep] combos={len(combos)} windows={WINDOWS}")

    by_window: dict[str, list[dict]] = {}
    t0 = time.time()
    for months in WINDOWS:
        wname = f"{months}m"
        sliced = slice_last_months(candles, months)
        # need warmup lookback inside slice — require enough bars
        rows = []
        for lb, band, gn, lev, sl in combos:
            if len(sliced) < lb + 48:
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
                )
            except Exception as e:
                continue
            d = asdict(res)
            d["window"] = wname
            d["score"] = res.score()
            rows.append(d)
        by_window[wname] = rows
        print(f"[sweep] {wname}: tested={len(rows)}")

    summary = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "windows": {}}

    for wname, rows in by_window.items():
        if not rows:
            summary["windows"][wname] = {"error": "no results"}
            continue
        best_ret = max(rows, key=lambda r: r["ret_pct"])
        best_risk = min(rows, key=lambda r: (r["max_dd_pct"], -r["ret_pct"]))
        best_score = max(rows, key=lambda r: r["score"])
        best_calmar = max(rows, key=lambda r: r["calmar_like"])
        # Pareto-ish top 5 by score
        top5 = sorted(rows, key=lambda r: r["score"], reverse=True)[:5]
        summary["windows"][wname] = {
            "n": len(rows),
            "best_return": _brief(best_ret),
            "lowest_drawdown": _brief(best_risk),
            "best_score_ret_over_dd": _brief(best_score),
            "best_calmar": _brief(best_calmar),
            "top5_score": [_brief(x) for x in top5],
        }

    # Cross-window: params that appear often in top scores
    key_fn = lambda r: (
        r["params"]["lookback_bars"],
        r["params"]["range_band"],
        r["params"]["grid_num"],
        r["params"]["lever"],
        r["params"]["sl_ratio"],
    )
    rank_sum: dict[tuple, float] = {}
    dd_sum: dict[tuple, float] = {}
    ret_sum: dict[tuple, float] = {}
    count: dict[tuple, int] = {}
    for wname, rows in by_window.items():
        for r in rows:
            k = key_fn(r)
            rank_sum[k] = rank_sum.get(k, 0.0) + r["score"]
            dd_sum[k] = dd_sum.get(k, 0.0) + r["max_dd_pct"]
            ret_sum[k] = ret_sum.get(k, 0.0) + r["ret_pct"]
            count[k] = count.get(k, 0) + 1

    # only params present in all windows
    robust = [
        {
            "params": {
                "lookback_bars": k[0],
                "range_band": k[1],
                "grid_num": k[2],
                "lever": k[3],
                "sl_ratio": k[4],
            },
            "avg_score": rank_sum[k] / count[k],
            "avg_ret_pct": ret_sum[k] / count[k],
            "avg_max_dd_pct": dd_sum[k] / count[k],
            "windows": count[k],
        }
        for k in rank_sum
        if count[k] == len(WINDOWS)
    ]
    robust_by_score = sorted(robust, key=lambda x: x["avg_score"], reverse=True)[:10]
    robust_low_dd = sorted(robust, key=lambda x: (x["avg_max_dd_pct"], -x["avg_ret_pct"]))[:10]
    robust_balanced = sorted(
        robust,
        key=lambda x: x["avg_ret_pct"] / max(x["avg_max_dd_pct"], 0.01),
        reverse=True,
    )[:10]

    summary["cross_window"] = {
        "top10_avg_score": robust_by_score,
        "top10_lowest_avg_dd": robust_low_dd,
        "top10_balanced_ret_over_dd": robust_balanced,
        "recommendation": robust_balanced[0] if robust_balanced else None,
    }

    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / "backtest_sweep_summary.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    # full dump compressed-ish
    full = RUNS / "backtest_sweep_full.json"
    full.write_text(
        json.dumps({w: by_window[w] for w in by_window}, ensure_ascii=False),
        encoding="utf-8",
    )
    elapsed = time.time() - t0
    print(f"[ok] wrote {out} and {full} in {elapsed:.1f}s")
    rec = summary["cross_window"]["recommendation"]
    print("\n=== RECOMMENDATION (best avg ret/dd across 1/3/6/12m) ===")
    print(json.dumps(rec, indent=2))
    print("\n=== PER WINDOW best_score ===")
    for w, block in summary["windows"].items():
        print(w, json.dumps(block.get("best_score_ret_over_dd"), ensure_ascii=False))
    return summary


def _brief(r: dict) -> dict:
    return {
        "params": r["params"],
        "ret_pct": round(r["ret_pct"], 4),
        "max_dd_pct": round(r["max_dd_pct"], 4),
        "sharpe_like": round(r["sharpe_like"], 4),
        "calmar_like": round(r["calmar_like"], 4),
        "score": round(r.get("score", r["ret_pct"] / max(r["max_dd_pct"], 0.01)), 4),
        "fills": r["fills"],
        "breakouts": r["breakouts"],
        "equity1": round(r["equity1"], 4),
    }


if __name__ == "__main__":
    sweep()
