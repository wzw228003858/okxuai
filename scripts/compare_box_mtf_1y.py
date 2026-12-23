#!/usr/bin/env python3
"""Compare 4H→1H MTF boxes vs current v2.1 on 1y dense plan-B."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_mtf import scan_boxes_mtf  # noqa: E402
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


def trade(candles, boxes, min_w=20.0):
    boxes = [b for b in boxes if b.width >= min_w]
    return brief(
        run_box_dense(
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
            max_width_pct=3.0,
        ).to_dict()
    )


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]
    print(f"[mtf] bars={len(candles)}")
    t0 = time.time()

    base_boxes = scan_boxes_v2(
        candles,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=True,
        min_reject_each=1,
        observe_bars=0,
        min_edge_buf=0.18,
    )
    base = {
        "quality": box_quality_stats(candles, base_boxes),
        "dense": trade(candles, base_boxes, 20),
    }

    grid = list(
        itertools.product(
            [10.0, 12.0, 16.0],  # htf tol
            [2, 3],  # htf tests
            [0.45, 0.55],  # htf er
            [2.5, 3.5],  # htf max width pct
            [True, False],  # ltf refine
            [15.0, 20.0],  # min width for trade
        )
    )
    rows = []
    for tol, tests, er, mw, refine, min_w in grid:
        boxes = scan_boxes_mtf(
            candles,
            htf_level_tol=tol,
            htf_min_tests=tests,
            htf_max_er=er,
            htf_max_width_pct=mw,
            htf_max_width=90.0,
            htf_require_reject=True,
            htf_min_reject=1,
            htf_min_edge_buf=0.10,
            ltf_refine=refine,
            ltf_min_edge_buf=0.18,
            ltf_require_reject=True,
        )
        if len(boxes) < 5:
            continue
        q = box_quality_stats(candles, boxes)
        d = trade(candles, boxes, min_w)
        rows.append(
            {
                "htf_level_tol": tol,
                "htf_min_tests": tests,
                "htf_max_er": er,
                "htf_max_width_pct": mw,
                "ltf_refine": refine,
                "min_box_width": min_w,
                "quality": q,
                "dense": d,
            }
        )

    rows.sort(
        key=lambda r: (r["dense"]["score"], r["dense"]["ret_pct"], -r["dense"]["max_dd_pct"]),
        reverse=True,
    )
    improved = [
        r
        for r in rows
        if r["dense"]["score"] > base["dense"]["score"]
        and r["dense"]["ret_pct"] >= base["dense"]["ret_pct"] * 0.85
    ]
    pick = improved[0] if improved else (rows[0] if rows else None)

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - t0, 1),
        "baseline_v21": base,
        "n": len(rows),
        "top": rows[:10],
        "improved": improved[:8],
        "recommend": pick,
    }
    path = RUNS / "box_mtf_compare_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} n={len(rows)} {out['elapsed_s']}s")
    print("BASE", base)
    print("BEST", pick)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
