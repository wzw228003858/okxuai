#!/usr/bin/env python3
"""Ultra-short XAU neutral grid sweep on 1m candles."""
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
# Keep same calendar windows; data depth may limit 6m/12m
WINDOWS = [1, 3, 6, 12]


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


def sweep(months_fetch: float = 3.0, force_fetch: bool = False):
    print(f"[fetch] XAU 1m candles months={months_fetch} ...")
    candles = load_or_fetch("XAU-USDT-SWAP", "1m", months=months_fetch, force=force_fetch)
    if not candles:
        raise SystemExit("no 1m candles")
    print(f"[fetch] n={len(candles)} start={candles[0][0]} end={candles[-1][0]}")

    # Ultra-short lookbacks in minutes
    lookbacks = [60, 240, 720, 1440]  # 1h / 4h / 12h / 1d
    bands = [0.85, 0.95, 1.05, 1.15]
    grids = [10, 20, 40]
    levers = [1, 2, 3]
    sls = [0.05, 0.1]

    combos = list(itertools.product(lookbacks, bands, grids, levers, sls))
    print(f"[sweep:1m] combos={len(combos)} windows={WINDOWS}")

    by_window: dict[str, list[dict]] = {}
    t0 = time.time()
    for months in WINDOWS:
        wname = f"{months}m"
        sliced = slice_last_months(candles, months)
        rows = []
        for lb, band, gn, lev, sl in combos:
            if len(sliced) < lb + 120:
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
            d = asdict(res)
            d["window"] = wname
            d["score"] = res.score()
            rows.append(d)
        by_window[wname] = rows
        print(f"[sweep:1m] {wname}: bars={len(sliced)} tested={len(rows)}")

    summary: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bar": "1m",
        "months_fetched": months_fetch,
        "n_candles": len(candles),
        "windows": {},
    }

    for wname, rows in by_window.items():
        if not rows:
            summary["windows"][wname] = {
                "error": "no results (insufficient 1m history for this window)"
            }
            continue
        best_ret = max(rows, key=lambda r: r["ret_pct"])
        best_risk = min(rows, key=lambda r: (r["max_dd_pct"], -r["ret_pct"]))
        best_score = max(rows, key=lambda r: r["score"])
        summary["windows"][wname] = {
            "n": len(rows),
            "best_return": _brief(best_ret),
            "lowest_drawdown": _brief(best_risk),
            "best_score_ret_over_dd": _brief(best_score),
            "top5_score": [_brief(x) for x in sorted(rows, key=lambda r: r["score"], reverse=True)[:5]],
        }

    key_fn = lambda r: (
        r["params"]["lookback_bars"],
        r["params"]["range_band"],
        r["params"]["grid_num"],
        r["params"]["lever"],
        r["params"]["sl_ratio"],
    )
    rank_sum: dict = {}
    dd_sum: dict = {}
    ret_sum: dict = {}
    count: dict = {}
    active_windows = [w for w, rows in by_window.items() if rows]
    for wname, rows in by_window.items():
        for r in rows:
            k = key_fn(r)
            rank_sum[k] = rank_sum.get(k, 0.0) + r["score"]
            dd_sum[k] = dd_sum.get(k, 0.0) + r["max_dd_pct"]
            ret_sum[k] = ret_sum.get(k, 0.0) + r["ret_pct"]
            count[k] = count.get(k, 0) + 1

    n_w = len(active_windows) or 1
    robust = [
        {
            "params": {
                "lookback_bars": k[0],
                "lookback_label": {60: "1h", 240: "4h", 720: "12h", 1440: "1d"}.get(k[0], str(k[0])),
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
        if count[k] == n_w
    ]
    robust_by_score = sorted(robust, key=lambda x: x["avg_score"], reverse=True)[:10]
    robust_low_dd = sorted(
        [x for x in robust if x["avg_ret_pct"] > -1e9],
        key=lambda x: (x["avg_max_dd_pct"], -x["avg_ret_pct"]),
    )[:10]
    robust_balanced = sorted(
        robust,
        key=lambda x: x["avg_ret_pct"] / max(x["avg_max_dd_pct"], 0.01),
        reverse=True,
    )[:10]

    summary["cross_window"] = {
        "active_windows": active_windows,
        "top10_avg_score": robust_by_score,
        "top10_lowest_avg_dd": robust_low_dd,
        "top10_balanced_ret_over_dd": robust_balanced,
        "recommendation": robust_by_score[0] if robust_by_score else None,
        "recommendation_2x": next((x for x in robust_by_score if x["params"]["lever"] == 2.0), None),
        "recommendation_low_risk": next(
            (x for x in robust_low_dd if x["avg_ret_pct"] > 0),
            robust_low_dd[0] if robust_low_dd else None,
        ),
    }

    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / "backtest_1m_sweep_summary.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    full = RUNS / "backtest_1m_sweep_full.json"
    full.write_text(json.dumps(by_window, ensure_ascii=False), encoding="utf-8")
    print(f"[ok] wrote {out} in {time.time() - t0:.1f}s")
    print(json.dumps(summary["cross_window"].get("recommendation"), indent=2))
    for w, block in summary["windows"].items():
        best = block.get("best_score_ret_over_dd") or block
        print(w, best if isinstance(best, dict) and "ret_pct" in best else block)
    return summary


if __name__ == "__main__":
    # 3 months of 1m ≈ 130k bars; enough for 1m+3m windows; try extend later
    months = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    force = "--force" in sys.argv
    sweep(months_fetch=months, force_fetch=force)
