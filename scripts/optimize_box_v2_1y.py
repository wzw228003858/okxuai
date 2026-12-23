#!/usr/bin/env python3
"""Optimize box_v2 + dense TP6 on last 365d — params + rule variants."""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import Box  # noqa: E402
from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def _filter_boxes(boxes: list[Box], *, min_width: float) -> list[Box]:
    if min_width <= 0:
        return boxes
    return [b for b in boxes if b.width >= min_width]


def _brief(d: dict) -> dict:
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
    print(f"[opt] 1y bars={len(candles)}")

    # cache boxes by detection key
    det_grid = list(
        itertools.product(
            [3.0, 5.0, 8.0],  # level_tol
            [2, 3],  # min_tests
            [0.40, 0.50],  # max_er
            [2.5, 3.0],  # max_width_pct
        )
    )
    box_cache: dict[tuple, list[Box]] = {}
    t0 = time.time()
    for tol, tests, er, mw in det_grid:
        key = (tol, tests, er, mw)
        box_cache[key] = scan_boxes_v2(
            candles,
            level_tol=tol,
            min_tests_each=tests,
            max_er=er,
            max_width_pct=mw,
            max_width=50.0,
            break_buffer_pct=0.02,
        )
    print(f"  scanned {len(box_cache)} detectors in {time.time()-t0:.1f}s")

    trade_grid = list(
        itertools.product(
            [1.0, 2.0, 3.0],  # step
            [6.0, 8.0, 10.0],  # take_profit
            [10, 20],  # lever
            [5, 10],  # max_lots
            [0.0002, 0.00008],  # fee taker vs maker-ish
            [0.0, 20.0],  # min box width
        )
    )

    rows = []
    baseline = None
    for (tol, tests, er, mw), boxes0 in box_cache.items():
        for step, tp, lev, lots, fee, min_w in trade_grid:
            if min_w > 0 and min_w < tp * 2:
                # need at least ~2*TP span for both sides to work
                continue
            boxes = _filter_boxes(boxes0, min_width=min_w)
            if len(boxes) < 5:
                continue
            try:
                res = run_box_dense(
                    candles,
                    boxes=boxes,
                    step=step,
                    take_profit=tp,
                    lever=float(lev),
                    max_lots=lots,
                    fee_rate=fee,
                    max_width_pct=mw,
                    margin=100.0,
                    bar_minutes=60,
                )
            except Exception:
                continue
            d = res.to_dict()
            row = {
                "v2_level_tol": tol,
                "v2_min_tests": tests,
                "v2_max_er": er,
                "max_width_pct": mw,
                "step": step,
                "take_profit": tp,
                "lever": lev,
                "max_lots": lots,
                "fee_rate": fee,
                "min_box_width": min_w,
                "boxes_seen": len(boxes),
                **_brief(d),
            }
            rows.append(row)
            if (
                tol == 5
                and tests == 3
                and er == 0.4
                and mw == 2.5
                and step == 1
                and tp == 6
                and lev == 20
                and lots == 10
                and fee == 0.0002
                and min_w == 0
            ):
                baseline = row

    # edge-focused: reuse densest profitable detectors but only via custom post-filter
    # Approximate edge-only by larger step + higher TP (fewer mid fills)

    def rank(r: dict) -> tuple:
        # primary: return, but penalize insane DD; require score>0
        if r["ret_pct"] <= 0:
            return (-1e9, 0, 0)
        # soft constraint: dd < 50
        pen = 0 if r["max_dd_pct"] < 40 else -50
        return (r["score"] + pen, r["ret_pct"], -r["max_dd_pct"])

    rows.sort(key=rank, reverse=True)
    top = rows[:15]
    # also best by raw return with dd<=35
    by_ret = sorted(
        [r for r in rows if r["max_dd_pct"] <= 35 and r["ret_pct"] > 0],
        key=lambda r: r["ret_pct"],
        reverse=True,
    )[:10]
    by_ret_loose = sorted(
        [r for r in rows if r["max_dd_pct"] <= 50 and r["ret_pct"] > 0],
        key=lambda r: r["ret_pct"],
        reverse=True,
    )[:10]

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "window": "365d",
        "n_combos": len(rows),
        "elapsed_s": round(time.time() - t0, 1),
        "baseline_current": baseline,
        "top_by_score": top,
        "top_ret_dd35": by_ret,
        "top_ret_dd50": by_ret_loose,
    }
    path = RUNS / "optimize_box_v2_1y.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} combos={len(rows)} elapsed={out['elapsed_s']}s")
    print("BASELINE:", json.dumps(baseline, ensure_ascii=False))
    print("BEST SCORE:", json.dumps(top[0] if top else None, ensure_ascii=False))
    print("BEST RET dd<=35:", json.dumps(by_ret[0] if by_ret else None, ensure_ascii=False))
    print("BEST RET dd<=50:", json.dumps(by_ret_loose[0] if by_ret_loose else None, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
