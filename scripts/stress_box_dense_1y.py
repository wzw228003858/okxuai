#!/usr/bin/env python3
"""Stress-test dense strategy: slippage + taker break fees + adverse fills.

  python scripts/stress_box_dense_1y.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402
from okxuai.live_common import contracts_per_lot  # noqa: E402

RUNS = ROOT / "runs"


def brief(d: dict) -> dict:
    keys = ["ret_pct", "max_dd_pct", "score", "trades", "win_rate", "tp_hits", "sl_hits", "equity1", "fee_paid"]
    out = {}
    for k in keys:
        v = d.get(k, 0)
        out[k] = round(v, 2) if isinstance(v, float) else v
    return out


def main() -> int:
    rec = {}
    p = RUNS / "recommend_box_dense_tp6.json"
    if p.exists():
        rec = json.loads(p.read_text(encoding="utf-8")).get("params") or {}

    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    c = [x for x in candles if int(x[0]) >= start]
    boxes = scan_boxes_v2(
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
    boxes = [b for b in boxes if b.width >= float(rec.get("min_box_width", 20))]

    common = dict(
        boxes=boxes,
        lookback=24,
        step=float(rec.get("step", 1)),
        take_profit=float(rec.get("take_profit", 10)),
        lever=float(rec.get("lever", 20)),
        margin=300.0,
        max_lots=int(rec.get("max_lots", 3)),
        edge_frac=float(rec.get("edge_frac", 0.35)),
        bar_minutes=60,
    )

    scenarios = [
        ("baseline", dict(slippage_pts=0.0, break_fee_rate=None, break_fill="close", max_fills_per_bar=0)),
        ("slip_0.2", dict(slippage_pts=0.2, break_fee_rate=None, break_fill="close", max_fills_per_bar=0)),
        ("taker_break", dict(slippage_pts=0.0, break_fee_rate=0.0005, break_fill="close", max_fills_per_bar=0)),
        ("adverse_break", dict(slippage_pts=0.0, break_fee_rate=0.0005, break_fill="adverse", max_fills_per_bar=0)),
        ("stress_full", dict(slippage_pts=0.3, break_fee_rate=0.0005, break_fill="adverse", max_fills_per_bar=2)),
    ]

    rows = []
    for name, kw in scenarios:
        d = run_box_dense(c, **common, **kw).to_dict()
        row = {"scenario": name, **kw, **brief(d)}
        rows.append(row)
        print(name, brief(d))

    last = float(c[-1][4])
    sz = contracts_per_lot(last=last, margin_usdt=300, lever=20, max_lots=3, ct_val=0.001)
    out = {
        "window": "365d",
        "margin": 300,
        "lever": 20,
        "last_px": last,
        "live_contracts_per_lot_example": sz,
        "scenarios": rows,
        "note": "stress_full = slip0.3 + taker break 5bps + adverse wick + max 2 fills/bar",
    }
    path = RUNS / "stress_box_dense_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("saved", path)
    print("live sz/lot @", last, "→", sz)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
