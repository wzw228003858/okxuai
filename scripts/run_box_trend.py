#!/usr/bin/env python3
"""Dedicated trend-box strategy CLI (separate from dense friction).

  python scripts/run_box_trend.py backtest [1H]
  python scripts/run_box_trend.py backtest --pyramid [1H]
  python scripts/run_box_trend.py plan [1H]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_trend import run_box_trend, tag_trend_boxes, trend_plan  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def _rec_file() -> dict:
    p = RUNS / "recommend_box_trend.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def _rec() -> dict:
    return _rec_file().get("params") or {
        "entry_frac": 0.25,
        "tp_frac": 0.45,
        "sma_n": 48,
        "min_box_width": 18.0,
        "max_lots": 1,
        "lever": 20.0,
        "pyramid": False,
    }


def cmd_backtest(bar: str = "1H", *, force_pyramid: bool = False) -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=14, force=False)
    end = int(candles[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    sliced = [c for c in candles if int(c[0]) >= start]
    file_rec = _rec_file()
    rec = dict(_rec())
    if force_pyramid:
        best = file_rec.get("best_pyramid") or {}
        rec["pyramid"] = True
        for k in (
            "max_lots",
            "pyramid_trigger_frac",
            "pyramid_pullback_frac",
            "pyramid_scale",
            "trail_activate_frac",
            "trail_gap_frac",
            "breakout_add",
        ):
            if k in best:
                rec[k] = best[k]
            elif k in (file_rec.get("params") or {}):
                rec[k] = file_rec["params"][k]
        rec["use_hard_tp"] = True
        rec["ride_breakout"] = True

    pyramid = bool(rec.get("pyramid"))
    d = run_box_trend(
        sliced,
        entry_frac=float(rec.get("entry_frac", 0.25)),
        tp_frac=float(rec.get("tp_frac", 0.45)),
        sma_n=int(rec.get("sma_n", 48)),
        min_box_width=float(rec.get("min_box_width", 18)),
        max_lots=int(rec.get("max_lots", 1)),
        lever=float(rec.get("lever", 20)),
        margin=float(rec.get("margin", 300)),
        pyramid=pyramid,
        pyramid_trigger_frac=float(rec.get("pyramid_trigger_frac", 0.35)),
        pyramid_pullback_frac=float(rec.get("pyramid_pullback_frac", 0.12)),
        pyramid_scale=float(rec.get("pyramid_scale", 0.7)),
        trail_activate_frac=float(rec.get("trail_activate_frac", 0.6)),
        trail_gap_frac=float(rec.get("trail_gap_frac", 0.25)),
        ride_breakout=bool(rec.get("ride_breakout", True)),
        breakout_add=bool(rec.get("breakout_add", False)),
        use_hard_tp=bool(rec.get("use_hard_tp", True)),
    ).to_dict()
    out = {"window": "365d", "strategy": "box_trend", **d}
    path = RUNS / "box_trend_backtest_latest.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in out if k != "params"}, indent=2))
    print("params", json.dumps(out["params"], indent=2))


def cmd_plan(bar: str = "1H") -> None:
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=14, force=False)
    rec = _rec()
    boxes = scan_boxes_v2(
        candles[-400:],
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width=50,
        require_reject=True,
        min_reject_each=1,
        min_edge_buf=0.18,
    )
    boxes = [b for b in boxes if b.width >= float(rec.get("min_box_width", 18))]
    boxes = tag_trend_boxes(candles[-400:], boxes, sma_n=int(rec.get("sma_n", 48)))
    live = [b for b in boxes if not b.broken]
    if not live:
        out = {"action": "flat", "reason": "no_trend_box"}
    else:
        box = live[-1]
        plan = trend_plan(
            box,
            entry_frac=float(rec.get("entry_frac", 0.25)),
            tp_frac=float(rec.get("tp_frac", 0.45)),
            rail_buffer=float(rec.get("rail_buffer", 1.0)),
            pyramid=bool(rec.get("pyramid")),
            pyramid_trigger_frac=float(rec.get("pyramid_trigger_frac", 0.35)),
            max_lots=int(rec.get("max_lots", 1)),
        )
        out = {
            "action": "place_trend_swing",
            "last": float(candles[-1][4]),
            **{k: plan[k] for k in plan if k != "box"},
            "box": box.to_dict(),
            "pyramid": bool(rec.get("pyramid")),
        }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    (RUNS / "box_trend_plan_latest.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def main() -> int:
    args = [a for a in sys.argv[1:] if a]
    force_pyramid = "--pyramid" in args
    args = [a for a in args if a != "--pyramid"]
    cmd = args[0] if args else "backtest"
    bar = args[1] if len(args) > 1 else "1H"
    if cmd == "backtest":
        cmd_backtest(bar, force_pyramid=force_pyramid)
    elif cmd == "plan":
        cmd_plan(bar)
    else:
        print("usage: run_box_trend.py [backtest|plan] [--pyramid] [1H]")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
