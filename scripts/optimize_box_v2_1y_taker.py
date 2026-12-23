#!/usr/bin/env python3
"""Focused 1y optimize under taker fee=2bps + edge_frac / min_width rules."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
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
        "boxes_traded": d["boxes_traded"],
        "fee_paid": round(d["fee_paid"], 2),
        "equity1": round(d["equity1"], 2),
    }


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]

    det_grid = list(itertools.product([5.0, 8.0], [2, 3], [0.4, 0.5], [2.5, 3.0]))
    cache = {}
    t0 = time.time()
    for tol, tests, er, mw in det_grid:
        cache[(tol, tests, er, mw)] = scan_boxes_v2(
            candles,
            level_tol=tol,
            min_tests_each=tests,
            max_er=er,
            max_width_pct=mw,
            max_width=50.0,
        )
    print(f"detectors={len(cache)}")

    trade_grid = list(
        itertools.product(
            [1.0, 2.0, 3.0],  # step
            [6.0, 8.0, 10.0],  # tp
            [20],  # lever fixed (live)
            [5, 10],  # lots
            [0.5, 0.35, 0.25],  # edge_frac
            [0.0, 20.0],  # min width
            [0.0002],  # taker fee only
        )
    )

    rows = []
    baseline = None
    for (tol, tests, er, mw), boxes0 in cache.items():
        for step, tp, lev, lots, ef, min_w, fee in trade_grid:
            boxes = [b for b in boxes0 if b.width >= min_w] if min_w else boxes0
            if len(boxes) < 5:
                continue
            d = run_box_dense(
                candles,
                boxes=boxes,
                step=step,
                take_profit=tp,
                lever=float(lev),
                max_lots=lots,
                fee_rate=fee,
                edge_frac=ef,
                max_width_pct=mw,
                margin=100.0,
                bar_minutes=60,
            ).to_dict()
            row = {
                "v2_level_tol": tol,
                "v2_min_tests": tests,
                "v2_max_er": er,
                "max_width_pct": mw,
                "step": step,
                "take_profit": tp,
                "lever": lev,
                "max_lots": lots,
                "edge_frac": ef,
                "min_box_width": min_w,
                "fee_rate": fee,
                "boxes_seen": len(boxes),
                **brief(d),
            }
            rows.append(row)
            if (
                tol == 5
                and tests == 3
                and abs(er - 0.4) < 1e-9
                and mw == 2.5
                and step == 1
                and tp == 6
                and lots == 10
                and ef == 0.5
                and min_w == 0
            ):
                baseline = row

    pos = [r for r in rows if r["ret_pct"] > 0]
    by_score = sorted(pos, key=lambda r: (r["score"], r["ret_pct"]), reverse=True)
    by_ret35 = sorted(
        [r for r in pos if r["max_dd_pct"] <= 35],
        key=lambda r: r["ret_pct"],
        reverse=True,
    )
    # prefer higher ret with score>=baseline score
    base_score = (baseline or {}).get("score", 2.0)
    improved = sorted(
        [r for r in pos if r["score"] >= base_score and r["ret_pct"] > (baseline or {}).get("ret_pct", 0)],
        key=lambda r: (r["ret_pct"], r["score"]),
        reverse=True,
    )

    pick = by_ret35[0] if by_ret35 else by_score[0]
    # balanced: max ret among dd<=30 and score>=2
    balanced = sorted(
        [r for r in pos if r["max_dd_pct"] <= 30 and r["score"] >= 2],
        key=lambda r: (r["ret_pct"], r["score"]),
        reverse=True,
    )

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "window": "365d",
        "fee": "taker_2bps",
        "n": len(rows),
        "elapsed_s": round(time.time() - t0, 1),
        "baseline": baseline,
        "best_score": by_score[:8],
        "best_ret_dd35": by_ret35[:8],
        "best_balanced_dd30": balanced[:8],
        "recommend": balanced[0] if balanced else pick,
    }
    path = RUNS / "optimize_box_v2_1y_taker.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} n={len(rows)} {out['elapsed_s']}s")
    print("BASELINE", json.dumps(baseline, ensure_ascii=False))
    print("RECOMMEND", json.dumps(out["recommend"], ensure_ascii=False))
    print("BEST RET dd<=35", json.dumps(by_ret35[0] if by_ret35 else None, ensure_ascii=False))
    print("BEST SCORE", json.dumps(by_score[0] if by_score else None, ensure_ascii=False))
    if improved:
        print("TOP IMPROVED", json.dumps(improved[0], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
