#!/usr/bin/env python3
"""Box + dense ladder: TP=6 points, stop on box break."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import scan_boxes  # noqa: E402
from okxuai.box_dense import dense_ladder_plan, run_box_dense  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def cmd_backtest(bar: str = "1H") -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=14, force=False)
    bar_minutes = 60 if bar.upper() in {"1H", "1h"} else 1

    # Fixed user rule: take_profit = 6
    take_profit = 6.0
    steps = [1.0, 2.0, 3.0]
    lookbacks = [24, 48]
    widths = [2.5, 3.0]
    levers = [1, 2]
    max_lots_list = [10, 20, 40]
    atr_ratios = [0.85, 0.95]

    combos = list(
        itertools.product(steps, lookbacks, widths, levers, max_lots_list, atr_ratios)
    )
    print(f"[box-dense] tp={take_profit} bar={bar} n={len(candles)} combos={len(combos)}")

    windows = [1, 3, 6, 12]
    by_w: dict[str, list] = {}
    t0 = time.time()
    for months in windows:
        wname = f"{months}m"
        end = int(candles[-1][0])
        start = end - months * 30 * 24 * 3600 * 1000
        sliced = [c for c in candles if int(c[0]) >= start]
        rows = []
        for step, lb, mw, lev, ml, ar in combos:
            if len(sliced) < lb + 50:
                continue
            try:
                res = run_box_dense(
                    sliced,
                    lookback=lb,
                    max_width_pct=mw,
                    step=step,
                    take_profit=take_profit,
                    lever=float(lev),
                    max_lots=ml,
                    max_atr_ratio=ar,
                    bar_minutes=bar_minutes,
                )
            except Exception:
                continue
            d = res.to_dict()
            d["window"] = wname
            rows.append(d)
        by_w[wname] = rows
        print(f"  {wname}: tested={len(rows)}")

    summary: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bar": bar,
        "strategy": "box_dense_tp6",
        "take_profit": take_profit,
        "windows": {},
    }
    for wname, rows in by_w.items():
        if not rows:
            summary["windows"][wname] = {"error": "no results"}
            continue
        pos = [r for r in rows if r["ret_pct"] > 0]
        pool = pos if pos else rows
        best = max(pool, key=lambda r: r["score"])
        densest = max(pool, key=lambda r: r["tp_hits"])
        summary["windows"][wname] = {
            "n": len(rows),
            "n_profitable": len(pos),
            "best_score": _brief(best),
            "most_tp_hits": _brief(densest),
        }

    key = lambda r: (
        r["params"]["step"],
        r["params"]["lookback"],
        r["params"]["max_width_pct"],
        r["params"]["lever"],
        r["params"]["max_lots"],
        r["params"]["max_atr_ratio"],
    )
    agg: dict = {}
    active = [w for w, rows in by_w.items() if rows]
    for rows in by_w.values():
        for r in rows:
            k = key(r)
            a = agg.setdefault(k, {"rets": [], "dds": [], "scores": [], "tps": []})
            a["rets"].append(r["ret_pct"])
            a["dds"].append(r["max_dd_pct"])
            a["scores"].append(r["score"])
            a["tps"].append(r["tp_hits"])

    robust = []
    for k, a in agg.items():
        if len(a["rets"]) < len(active):
            continue
        if min(a["rets"]) <= 0:
            continue
        robust.append(
            {
                "params": {
                    "step": k[0],
                    "lookback": k[1],
                    "max_width_pct": k[2],
                    "lever": k[3],
                    "max_lots": k[4],
                    "max_atr_ratio": k[5],
                    "take_profit": take_profit,
                },
                "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                "avg_score": sum(a["scores"]) / len(a["scores"]),
                "avg_tp_hits": sum(a["tps"]) / len(a["tps"]),
                "min_ret_pct": min(a["rets"]),
                "windows": len(a["rets"]),
            }
        )
    robust = sorted(robust, key=lambda x: x["avg_score"], reverse=True)
    if not robust:
        soft = []
        for k, a in agg.items():
            if len(a["rets"]) < len(active):
                continue
            soft.append(
                {
                    "params": {
                        "step": k[0],
                        "lookback": k[1],
                        "max_width_pct": k[2],
                        "lever": k[3],
                        "max_lots": k[4],
                        "max_atr_ratio": k[5],
                        "take_profit": take_profit,
                    },
                    "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                    "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                    "avg_score": sum(a["scores"]) / len(a["scores"]),
                    "avg_tp_hits": sum(a["tps"]) / len(a["tps"]),
                    "min_ret_pct": min(a["rets"]),
                    "windows": len(a["rets"]),
                    "note": "not_all_windows_green",
                }
            )
        robust = sorted(soft, key=lambda x: x["avg_score"], reverse=True)

    # prefer denser step among top scores
    pick = robust[0] if robust else None
    if robust:
        top = robust[:10]
        pick = min(top, key=lambda x: (x["params"]["step"], -x["avg_score"]))

    summary["cross_window"] = {
        "active_windows": active,
        "top10": robust[:10],
        "recommendation": pick,
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / "box_dense_tp6_summary.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (RUNS / "box_dense_tp6_full.json").write_text(
        json.dumps(by_w, ensure_ascii=False), encoding="utf-8"
    )
    if pick:
        (RUNS / "recommend_box_dense_tp6.json").write_text(
            json.dumps(pick, indent=2), encoding="utf-8"
        )
    print(f"[ok] {out} elapsed={time.time()-t0:.1f}s")
    print(json.dumps(pick, indent=2))


def cmd_plan(bar: str = "1H") -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=14 if bar == "1H" else 7 / 30)
    rec = {}
    p = RUNS / "recommend_box_dense_tp6.json"
    if p.exists():
        rec = json.loads(p.read_text(encoding="utf-8")).get("params") or {}
    lookback = int(rec.get("lookback", 24))
    boxes = scan_boxes(
        candles,
        lookback=lookback,
        max_width_pct=float(rec.get("max_width_pct", 3.0)),
        max_atr_ratio=float(rec.get("max_atr_ratio", 0.95)),
        break_buffer_pct=0.02,
    )
    live = [b for b in boxes if not b.broken]
    if not live:
        out = {"action": "flat", "reason": "no_active_box", "last_box": boxes[-1].to_dict() if boxes else None}
        print(json.dumps(out, indent=2))
        (RUNS / "box_dense_plan_latest.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        return
    box = live[-1]
    plan = dense_ladder_plan(
        box,
        step=float(rec.get("step", 1.0)),
        take_profit=float(rec.get("take_profit", 6.0)),
    )
    plan["action"] = "place_dense_orders"
    plan["last"] = float(candles[-1][4])
    print(json.dumps({k: plan[k] for k in plan if k not in {"buys", "sells"}}, indent=2))
    print(f"buys={plan['n_buy_orders']} sells={plan['n_sell_orders']} step={plan['step']} tp={plan['take_profit']}")
    (RUNS / "box_dense_plan_latest.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")


def _brief(r: dict) -> dict:
    return {
        "params": r["params"],
        "ret_pct": round(r["ret_pct"], 4),
        "max_dd_pct": round(r["max_dd_pct"], 4),
        "score": round(r["score"], 4),
        "trades": r["trades"],
        "tp_hits": r["tp_hits"],
        "sl_hits": r["sl_hits"],
        "win_rate": round(r.get("win_rate", 0), 4),
        "boxes_seen": r["boxes_seen"],
        "equity1": round(r["equity1"], 4),
    }


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "backtest"
    bar = sys.argv[2] if len(sys.argv) > 2 else "1H"
    if cmd == "backtest":
        cmd_backtest(bar)
    elif cmd == "plan":
        cmd_plan(bar)
    else:
        print("usage: run_box_dense.py [backtest|plan] [1H|1m]")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
