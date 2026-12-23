#!/usr/bin/env python3
"""Gate: only allow ultra-short dense 1m grid when recent windows are profitable."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.backtest import run_neutral_grid, slice_last_months  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

# Candidate high-density presets (from design intent)
PRESETS = [
    {"lookback_bars": 30, "range_band": 0.85, "grid_num": 80, "lever": 2.0, "sl_ratio": 0.1},
    {"lookback_bars": 60, "range_band": 0.85, "grid_num": 100, "lever": 2.0, "sl_ratio": 0.1},
    {"lookback_bars": 60, "range_band": 0.7, "grid_num": 100, "lever": 1.0, "sl_ratio": 0.05},
    {"lookback_bars": 15, "range_band": 0.85, "grid_num": 100, "lever": 2.0, "sl_ratio": 0.1},
    {"lookback_bars": 120, "range_band": 0.95, "grid_num": 80, "lever": 2.0, "sl_ratio": 0.1},
]


def main() -> int:
    candles = load_or_fetch("XAU-USDT-SWAP", "1m", months=7 / 30, force=False)
    results = []
    for preset in PRESETS:
        ok_windows = []
        detail = []
        for days in (1, 3, 7):
            sliced = slice_last_months(candles, days / 30.0)
            if len(sliced) < preset["lookback_bars"] + 60:
                detail.append({"days": days, "skip": True})
                continue
            res = run_neutral_grid(
                sliced,
                lookback_bars=preset["lookback_bars"],
                range_band=preset["range_band"],
                grid_num=preset["grid_num"],
                lever=preset["lever"],
                margin=100.0,
                sl_ratio=preset["sl_ratio"],
                rebalance_bars=preset["lookback_bars"],
                bar_minutes=1,
            )
            fph = res.fills / max(res.hours, 1)
            detail.append(
                {
                    "days": days,
                    "ret_pct": round(res.ret_pct, 4),
                    "max_dd_pct": round(res.max_dd_pct, 4),
                    "fills_per_hour": round(fph, 2),
                }
            )
            if res.ret_pct > 0:
                ok_windows.append(days)
        # require 3d and 7d both profitable to arm
        armed = (3 in ok_windows) and (7 in ok_windows)
        results.append({"preset": preset, "armed": armed, "ok_windows": ok_windows, "detail": detail})

    armed_list = [r for r in results if r["armed"]]
    # pick highest avg fills among armed, else none
    pick = None
    if armed_list:
        def avg_fph(r):
            xs = [d["fills_per_hour"] for d in r["detail"] if "fills_per_hour" in d]
            return sum(xs) / len(xs) if xs else 0

        pick = max(armed_list, key=avg_fph)

    out = {
        "style": "ultra_short_dense_1m",
        "rule": "arm only if 3d AND 7d backtests both profitable; then max fill density",
        "armed": bool(pick),
        "run_this": pick["preset"] if pick else None,
        "candidates": results,
        "message": (
            "DENSE_1M_ARMED — high density ultra-short allowed"
            if pick
            else "DENSE_1M_DISARMED — no profitable ultra-short dense regime; do not run"
        ),
    }
    path = ROOT / "runs" / "dense_1m_gate.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(out["message"])
    print(json.dumps(out["run_this"], indent=2))
    print(f"wrote {path}")
    return 0 if pick else 2


if __name__ == "__main__":
    raise SystemExit(main())
