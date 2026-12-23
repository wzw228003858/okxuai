#!/usr/bin/env python3
"""Scan sideways boxes and backtest in-box swing (buy low / sell high)."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import scan_boxes  # noqa: E402
from okxuai.box_swing import latest_box_signal, run_box_swing  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def cmd_scan(bar: str = "1H", months: float = 14) -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=months, force=False)
    boxes = scan_boxes(candles, lookback=48 if bar == "1H" else 240)
    rows = []
    for b in boxes[-30:]:
        d = b.to_dict()
        d["start_ts"] = candles[b.start_i][0]
        d["end_ts"] = candles[min(b.end_i - 1, len(candles) - 1)][0]
        rows.append(d)
    sig = latest_box_signal(candles, lookback=48 if bar == "1H" else 240)
    out = {
        "bar": bar,
        "n_candles": len(candles),
        "n_boxes": len(boxes),
        "recent_boxes": rows,
        "signal": sig,
    }
    path = RUNS / "box_scan_latest.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"boxes={len(boxes)}")
    print(json.dumps(sig, indent=2))
    print(f"wrote {path}")


def cmd_backtest(bar: str = "1H", months: float = 14) -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=months, force=False)
    bar_minutes = 60 if bar.upper() in {"1H", "1h"} else 1

    lookbacks = [24, 48, 72, 96] if bar_minutes == 60 else [60, 120, 240, 480]
    widths = [1.5, 2.0, 2.5, 3.0]
    zones = [0.15, 0.2, 0.25]
    levers = [1, 2, 3]
    atr_ratios = [0.75, 0.85, 0.95]

    combos = list(itertools.product(lookbacks, widths, zones, levers, atr_ratios))
    print(f"[box-swing] bar={bar} candles={len(candles)} combos={len(combos)}")

    windows = [1, 3, 6, 12] if bar_minutes == 60 else [3 / 30, 7 / 30, 14 / 30]
    window_names = [f"{w}m" if bar_minutes == 60 else f"{int(w*30)}d" for w in windows]

    by_w: dict[str, list] = {}
    t0 = time.time()
    for w, wname in zip(windows, window_names):
        end = int(candles[-1][0])
        start = end - int(float(w) * 30 * 24 * 3600 * 1000)
        sliced = [c for c in candles if int(c[0]) >= start]
        rows = []
        for lb, mw, zone, lev, ar in combos:
            if len(sliced) < lb + 50:
                continue
            try:
                res = run_box_swing(
                    sliced,
                    lookback=lb,
                    max_width_pct=mw,
                    entry_zone=zone,
                    exit_zone=zone,
                    lever=float(lev),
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
        "strategy": "box_swing",
        "windows": {},
    }
    for wname, rows in by_w.items():
        if not rows:
            summary["windows"][wname] = {"error": "no results"}
            continue
        pos = [r for r in rows if r["ret_pct"] > 0]
        pool = pos if pos else rows
        best = max(pool, key=lambda r: r["score"])
        best_ret = max(rows, key=lambda r: r["ret_pct"])
        low_dd = min(rows, key=lambda r: (r["max_dd_pct"], -r["ret_pct"]))
        summary["windows"][wname] = {
            "n": len(rows),
            "n_profitable": len(pos),
            "best_score": _brief(best),
            "best_return": _brief(best_ret),
            "lowest_dd": _brief(low_dd),
        }

    # cross-window robust among always-profitable
    key = lambda r: (
        r["params"]["lookback"],
        r["params"]["max_width_pct"],
        r["params"]["entry_zone"],
        r["params"]["lever"],
        r["params"]["max_atr_ratio"],
    )
    agg: dict = {}
    active = [w for w, rows in by_w.items() if rows]
    for rows in by_w.values():
        for r in rows:
            k = key(r)
            a = agg.setdefault(k, {"rets": [], "dds": [], "scores": [], "boxes": []})
            a["rets"].append(r["ret_pct"])
            a["dds"].append(r["max_dd_pct"])
            a["scores"].append(r["score"])
            a["boxes"].append(r["boxes_seen"])

    robust = []
    for k, a in agg.items():
        if len(a["rets"]) < len(active):
            continue
        if min(a["rets"]) <= 0:
            continue
        robust.append(
            {
                "params": {
                    "lookback": k[0],
                    "max_width_pct": k[1],
                    "entry_zone": k[2],
                    "exit_zone": k[2],
                    "lever": k[3],
                    "max_atr_ratio": k[4],
                },
                "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                "avg_score": sum(a["scores"]) / len(a["scores"]),
                "min_ret_pct": min(a["rets"]),
                "avg_boxes": sum(a["boxes"]) / len(a["boxes"]),
                "windows": len(a["rets"]),
            }
        )
    robust = sorted(robust, key=lambda x: x["avg_score"], reverse=True)
    if not robust:
        # fallback: best average score even if some windows red
        soft = []
        for k, a in agg.items():
            if len(a["rets"]) < len(active):
                continue
            soft.append(
                {
                    "params": {
                        "lookback": k[0],
                        "max_width_pct": k[1],
                        "entry_zone": k[2],
                        "exit_zone": k[2],
                        "lever": k[3],
                        "max_atr_ratio": k[4],
                    },
                    "avg_ret_pct": sum(a["rets"]) / len(a["rets"]),
                    "avg_max_dd_pct": sum(a["dds"]) / len(a["dds"]),
                    "avg_score": sum(a["scores"]) / len(a["scores"]),
                    "min_ret_pct": min(a["rets"]),
                    "windows": len(a["rets"]),
                    "note": "not_profitable_in_all_windows",
                }
            )
        robust = sorted(soft, key=lambda x: x["avg_score"], reverse=True)

    summary["cross_window"] = {
        "active_windows": active,
        "top10": robust[:10],
        "recommendation": robust[0] if robust else None,
    }

    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"box_swing_{bar.replace(':', '')}_summary.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (RUNS / f"box_swing_{bar.replace(':', '')}_full.json").write_text(
        json.dumps(by_w, ensure_ascii=False), encoding="utf-8"
    )
    if robust:
        (RUNS / "recommend_box_swing.json").write_text(
            json.dumps(robust[0], indent=2), encoding="utf-8"
        )
    print(f"[ok] {out} elapsed={time.time()-t0:.1f}s")
    print(json.dumps(summary["cross_window"]["recommendation"], indent=2))


def _brief(r: dict) -> dict:
    return {
        "params": r["params"],
        "ret_pct": round(r["ret_pct"], 4),
        "max_dd_pct": round(r["max_dd_pct"], 4),
        "score": round(r["score"], 4),
        "trades": r["trades"],
        "wins": r["wins"],
        "boxes_seen": r["boxes_seen"],
        "boxes_traded": r["boxes_traded"],
        "breakouts": r["breakouts"],
        "equity1": round(r["equity1"], 4),
    }


def main() -> int:
    RUNS.mkdir(parents=True, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "backtest"
    bar = sys.argv[2] if len(sys.argv) > 2 else "1H"
    if cmd == "scan":
        cmd_scan(bar=bar)
    elif cmd == "backtest":
        cmd_backtest(bar=bar)
    elif cmd == "signal":
        candles = load_or_fetch("XAU-USDT-SWAP", bar, months=3 if bar == "1H" else 7 / 30)
        rec = {}
        p = RUNS / "recommend_box_swing.json"
        if p.exists():
            rec = json.loads(p.read_text(encoding="utf-8")).get("params") or {}
        sig = latest_box_signal(
            candles,
            lookback=int(rec.get("lookback", 48)),
            max_width_pct=float(rec.get("max_width_pct", 2.5)),
            entry_zone=float(rec.get("entry_zone", 0.2)),
            max_atr_ratio=float(rec.get("max_atr_ratio", 0.85)),
        )
        print(json.dumps(sig, indent=2))
        (RUNS / "box_signal_latest.json").write_text(json.dumps(sig, indent=2), encoding="utf-8")
    else:
        print("usage: run_box.py [scan|backtest|signal] [1H|1m]")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
