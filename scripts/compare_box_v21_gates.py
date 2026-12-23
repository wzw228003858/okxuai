#!/usr/bin/env python3
"""Sweep v2.1 arm-quality gates vs plan-B trading on 1y."""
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


def trade_run(candles, boxes):
    boxes = [b for b in boxes if b.width >= 20]
    d = run_box_dense(
        candles,
        boxes=boxes,
        step=1.0,
        take_profit=10.0,
        lever=20.0,
        max_lots=5,
        edge_frac=0.35,
        fee_rate=0.0002,
        margin=100.0,
        bar_minutes=60,
        max_width_pct=2.5,
    ).to_dict()
    return brief(d)


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    t0 = time.time()

    # plan B baseline detector (no v2.1 gates)
    base_boxes = scan_boxes_v2(
        candles,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=False,
        min_reject_each=0,
        observe_bars=0,
        min_pred_life=0,
        min_edge_buf=0.0,
        max_box_atr_ratio=9.0,
        max_recent_range_frac=9.0,
    )
    base = {
        "quality": box_quality_stats(candles, base_boxes),
        "dense": trade_run(candles, base_boxes),
    }

    grid = list(
        itertools.product(
            [True, False],  # require_reject
            [1, 2],  # min_reject
            [0, 2],  # observe
            [0.18, 0.22, 0.25],  # min_edge_buf
            [0.85, 0.95, 9.0],  # max atr ratio (9=off)
            [0.55, 0.70, 9.0],  # max recent rr (9=off)
        )
    )
    rows = []
    for req, nrej, obs, ebuf, atr_r, rr in grid:
        if not req and nrej != 1:
            continue  # skip dup when reject off
        boxes = scan_boxes_v2(
            candles,
            level_tol=8,
            min_tests_each=3,
            max_er=0.4,
            max_width_pct=2.5,
            max_width=50,
            require_reject=req,
            min_reject_each=nrej if req else 0,
            observe_bars=obs,
            min_pred_life=0,
            min_edge_buf=ebuf,
            max_box_atr_ratio=atr_r,
            max_recent_range_frac=rr,
        )
        if len(boxes) < 8:
            continue
        q = box_quality_stats(candles, boxes)
        d = trade_run(candles, boxes)
        rows.append(
            {
                "require_reject": req,
                "min_reject_each": nrej if req else 0,
                "observe_bars": obs,
                "min_edge_buf": ebuf,
                "max_box_atr_ratio": atr_r,
                "max_recent_range_frac": rr,
                "quality": q,
                "dense": d,
            }
        )

    def rank(r):
        d = r["dense"]
        q = r["quality"]
        if d["ret_pct"] <= 0:
            return (-1e9,)
        # prefer score, then ret, penalize very short boxes
        return (
            d["score"] - 8 * float(q.get("pct_after_le4") or 0) + 0.15 * float(q.get("med_after") or 0),
            d["ret_pct"],
            -d["max_dd_pct"],
        )

    rows.sort(key=rank, reverse=True)
    # also best score raw among ret >= 0.9 * base
    base_ret = base["dense"]["ret_pct"]
    near = [r for r in rows if r["dense"]["ret_pct"] >= base_ret * 0.9]
    near.sort(key=lambda r: (r["dense"]["score"], r["dense"]["ret_pct"]), reverse=True)

    improved = [
        r
        for r in rows
        if r["dense"]["score"] > base["dense"]["score"]
        and r["dense"]["max_dd_pct"] <= base["dense"]["max_dd_pct"] + 1.0
    ]
    improved.sort(key=lambda r: (r["dense"]["score"], r["dense"]["ret_pct"]), reverse=True)

    pick = improved[0] if improved else (near[0] if near else (rows[0] if rows else None))

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - t0, 1),
        "baseline_B": base,
        "n": len(rows),
        "top": rows[:10],
        "improved_vs_B": improved[:8],
        "recommend": pick,
    }
    path = RUNS / "box_v21_gates_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} n={len(rows)} {out['elapsed_s']}s")
    print("BASE", base)
    print("RECOMMEND", pick)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
