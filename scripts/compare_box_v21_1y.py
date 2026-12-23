#!/usr/bin/env python3
"""Compare plan-B trading on v2 vs v2.1 detection gates (1y)."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import box_quality_stats, scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def brief(d: dict) -> dict:
    return {
        "ret_pct": round(d["ret_pct"], 2),
        "max_dd_pct": round(d["max_dd_pct"], 2),
        "score": round(d["score"], 3),
        "trades": d["trades"],
        "tp_hits": d["tp_hits"],
        "sl_hits": d["sl_hits"],
        "win_rate": round(d.get("win_rate", 0), 3),
        "boxes_seen": d["boxes_seen"],
        "boxes_traded": d["boxes_traded"],
        "fee_paid": round(d["fee_paid"], 2),
        "equity1": round(d["equity1"], 2),
    }


def run_one(candles, boxes, trade: dict) -> dict:
    boxes_f = boxes
    min_w = float(trade.get("min_box_width") or 0)
    if min_w > 0:
        boxes_f = [b for b in boxes if b.width >= min_w]
    d = run_box_dense(
        candles,
        boxes=boxes_f,
        step=float(trade["step"]),
        take_profit=float(trade["take_profit"]),
        lever=float(trade["lever"]),
        max_lots=int(trade["max_lots"]),
        edge_frac=float(trade["edge_frac"]),
        fee_rate=0.0002,
        margin=100.0,
        bar_minutes=60,
        max_width_pct=float(trade["max_width_pct"]),
    ).to_dict()
    return brief(d)


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    print(f"[v21] bars={len(candles)}")

    trade_b = {
        "step": 1.0,
        "take_profit": 10.0,
        "lever": 20.0,
        "max_lots": 5,
        "edge_frac": 0.35,
        "min_box_width": 20.0,
        "max_width_pct": 2.5,
    }

    t0 = time.time()
    # baseline: old v2 behavior ≈ require_reject False, observe 0, min_pred 0
    base_boxes = scan_boxes_v2(
        candles,
        level_tol=8.0,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50.0,
        require_reject=False,
        min_reject_each=0,
        observe_bars=0,
        min_pred_life=0.0,
    )
    base_q = box_quality_stats(candles, base_boxes)
    base_d = run_one(candles, base_boxes, trade_b)

    # sweep v2.1 gates
    grid = list(
        itertools.product(
            [True],  # require_reject
            [1, 2],  # min_reject_each
            [0, 2, 3, 4],  # observe_bars
            [0.0, 8.0, 10.0, 12.0, 14.0],  # min_pred_life
            [2, 3],  # min_tests_each
        )
    )
    rows = []
    for req, nrej, obs, life, tests in grid:
        boxes = scan_boxes_v2(
            candles,
            level_tol=8.0,
            min_tests_each=tests,
            max_er=0.4,
            max_width_pct=2.5,
            max_width=50.0,
            require_reject=req,
            min_reject_each=nrej,
            observe_bars=obs,
            min_pred_life=life,
        )
        if len(boxes) < 3:
            continue
        q = box_quality_stats(candles, boxes)
        d = run_one(candles, boxes, trade_b)
        rows.append(
            {
                "require_reject": req,
                "min_reject_each": nrej,
                "observe_bars": obs,
                "min_pred_life": life,
                "min_tests_each": tests,
                "quality": q,
                "dense": d,
            }
        )

    # rank: prefer higher score, then ret, then longer med_after / lower short%
    def rank(r: dict) -> tuple:
        d, q = r["dense"], r["quality"]
        if d["ret_pct"] <= 0:
            return (-1e9,)
        short_pen = -10 * float(q.get("pct_after_le4") or 0)
        after_bonus = 0.3 * float(q.get("med_after") or 0)
        return (d["score"] + short_pen + after_bonus, d["ret_pct"], -d["max_dd_pct"])

    rows.sort(key=rank, reverse=True)
    best = rows[0] if rows else None

    # also best by med_after among profitable
    by_life = sorted(
        [r for r in rows if r["dense"]["ret_pct"] > base_d["ret_pct"] * 0.8],
        key=lambda r: (
            r["quality"].get("med_after", 0),
            -r["quality"].get("pct_after_le4", 1),
            r["dense"]["score"],
        ),
        reverse=True,
    )

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "window": "365d",
        "trade": trade_b,
        "baseline_v2": {"quality": base_q, "dense": base_d},
        "n_combos": len(rows),
        "elapsed_s": round(time.time() - t0, 1),
        "top": rows[:12],
        "best_life_among_near_ret": by_life[:8],
        "recommend": best,
    }
    path = RUNS / "box_v21_compare_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} elapsed={out['elapsed_s']}s combos={len(rows)}")
    print("BASE", json.dumps({"q": base_q, "d": base_d}, ensure_ascii=False))
    if best:
        print("BEST", json.dumps(best, ensure_ascii=False))
    if by_life:
        print("BEST_LIFE", json.dumps(by_life[0], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
