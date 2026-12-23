#!/usr/bin/env python3
"""Unified: SMA judges trend boxes; range boxes use dense. One book.

  python scripts/run_box_unified.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_unified import run_box_unified  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def brief(d: dict) -> dict:
    keys = [
        "ret_pct",
        "max_dd_pct",
        "score",
        "trades",
        "win_rate",
        "dense_trades",
        "trend_trades",
        "n_range_boxes",
        "n_trend_boxes",
        "equity1",
    ]
    out = {}
    for k in keys:
        if k not in d:
            continue
        v = d[k]
        out[k] = round(v, 2) if isinstance(v, float) else v
    return out


def main() -> int:
    rec_path = RUNS / "recommend_box_unified.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8")).get("params") or {} if rec_path.exists() else {}
    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles[-1][0])
    MARGIN = float(rec.get("margin", 300))
    LEVER = float(rec.get("lever", 20))
    out: dict = {"margin": MARGIN, "lever": LEVER, "windows": []}

    def mk_boxes(c):
        return scan_boxes_v2(
            c,
            level_tol=float(rec.get("v2_level_tol", 8)),
            min_tests_each=int(rec.get("v2_min_tests", 3)),
            max_er=float(rec.get("v2_max_er", 0.4)),
            max_width_pct=2.5,
            max_width=50,
            require_reject=True,
            min_reject_each=1,
            min_edge_buf=float(rec.get("v2_min_edge_buf", 0.18)),
        )

    for name, days in [("90d", 90), ("180d", 180), ("365d", 365)]:
        start = end - days * 24 * 3600 * 1000
        c = [x for x in candles if int(x[0]) >= start]
        bb = mk_boxes(c)
        d = run_box_dense(
            c,
            boxes=[b for b in bb if b.width >= 20],
            lookback=24,
            step=1,
            take_profit=float(rec.get("take_profit", 10)),
            lever=LEVER,
            margin=MARGIN,
            max_lots=int(rec.get("max_dense_lots", 3)),
            edge_frac=float(rec.get("edge_frac", 0.35)),
            bar_minutes=60,
        ).to_dict()
        u = run_box_unified(
            c,
            boxes=mk_boxes(c),
            take_profit=float(rec.get("take_profit", 10)),
            edge_frac=float(rec.get("edge_frac", 0.35)),
            max_dense_lots=int(rec.get("max_dense_lots", 3)),
            min_box_width=float(rec.get("min_box_width", 20)),
            min_trend_box_width=float(rec.get("min_trend_box_width", 18)),
            sma_n=int(rec.get("sma_n", 48)),
            min_slope=float(rec.get("min_slope", 0.005)),
            trend_entry_frac=float(rec.get("trend_entry_frac", 0.3)),
            trend_tp_frac=float(rec.get("trend_tp_frac", 0.55)),
            lever=LEVER,
            margin=MARGIN,
        ).to_dict()
        out["windows"].append(
            {
                "window": name,
                "dense_only": brief({**d, "dense_trades": d["trades"], "trend_trades": 0}),
                "unified": brief(u),
            }
        )
        print(
            name,
            "dense",
            round(d["ret_pct"], 1),
            "uni",
            round(u["ret_pct"], 1),
            "range/trend",
            f"{u['n_range_boxes']}/{u['n_trend_boxes']}",
            "d/t",
            f"{u['dense_trades']}/{u['trend_trades']}",
        )

    (RUNS / "overall_backtest_latest.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out["windows"][-1], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
