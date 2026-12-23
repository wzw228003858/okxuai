#!/usr/bin/env python3
"""Parallel compare box v1 (window) vs v2 (swing structure + second test) on dense TP6."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import scan_boxes  # noqa: E402
from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import box_quality_stats, scan_boxes_v2  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


def _load_rec() -> dict:
    p = RUNS / "recommend_box_dense_tp6.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("params") or {}


def _dense_brief(d: dict) -> dict:
    return {
        "ret_pct": round(d["ret_pct"], 4),
        "max_dd_pct": round(d["max_dd_pct"], 4),
        "score": round(d["score"], 4),
        "trades": d["trades"],
        "tp_hits": d["tp_hits"],
        "sl_hits": d["sl_hits"],
        "win_rate": round(d.get("win_rate", 0), 4),
        "boxes_seen": d["boxes_seen"],
        "boxes_traded": d["boxes_traded"],
        "equity1": round(d["equity1"], 4),
        "avg_hold_bars": round(d.get("avg_hold_bars", 0), 2),
    }


def _count_in_box_tp6(candles: list, boxes: list, take_profit: float = 6.0) -> dict:
    """How many times price could have tagged ±TP6 from mid after detect."""
    hits = 0
    bars = 0
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        for i in range(det, min(b.end_i, len(candles))):
            bars += 1
            h, l = float(candles[i][2]), float(candles[i][3])
            # crude: mid±tp reachable within remaining box
            mid = b.mid
            if h >= mid + take_profit or l <= mid - take_profit:
                hits += 1
            # also edge-to-edge: low+tp or high-tp
            if h >= b.low + take_profit:
                hits += 1
            if l <= b.high - take_profit:
                hits += 1
    return {"tp6_bar_signals": hits, "tradeable_bars": bars}


def run_window(candles: list, months: int, rec: dict) -> dict:
    end = int(candles[-1][0])
    start = end - months * 30 * 24 * 3600 * 1000
    sliced = [c for c in candles if int(c[0]) >= start]
    if len(sliced) < 200:
        return {"error": "too_short", "n": len(sliced)}

    common = dict(
        step=float(rec.get("step", 1.0)),
        take_profit=float(rec.get("take_profit", 6.0)),
        lever=float(rec.get("lever", 20.0)),
        max_lots=int(rec.get("max_lots", 10)),
        margin=100.0,
        bar_minutes=60,
        max_width_pct=float(rec.get("max_width_pct", 2.5)),
        break_buffer_pct=0.02,
    )

    v1_boxes = scan_boxes(
        sliced,
        lookback=int(rec.get("lookback", 24)),
        max_width_pct=common["max_width_pct"],
        max_atr_ratio=float(rec.get("max_atr_ratio", 0.95)),
        max_er=float(rec.get("max_er", 0.45)),
        min_mid_crosses=int(rec.get("min_mid_crosses", 2)),
        max_width=float(rec.get("max_width", 50)),
        break_buffer_pct=0.02,
    )
    v2_boxes = scan_boxes_v2(
        sliced,
        max_width_pct=common["max_width_pct"],
        max_width=float(rec.get("max_width", 50)),
        max_er=float(rec.get("v2_max_er") or 0.40),
        level_tol=float(rec.get("v2_level_tol") or 5.0),
        min_tests_each=int(rec.get("v2_min_tests") or 3),
        break_buffer_pct=0.02,
    )

    v1_bt = run_box_dense(
        sliced,
        lookback=int(rec.get("lookback", 24)),
        max_atr_ratio=float(rec.get("max_atr_ratio", 0.95)),
        boxes=v1_boxes,
        **common,
    ).to_dict()
    v2_bt = run_box_dense(
        sliced,
        lookback=24,
        boxes=v2_boxes,
        **common,
    ).to_dict()

    return {
        "n_bars": len(sliced),
        "v1": {
            "quality": box_quality_stats(sliced, v1_boxes),
            "tp6_proxy": _count_in_box_tp6(sliced, v1_boxes),
            "dense": _dense_brief(v1_bt),
        },
        "v2": {
            "quality": box_quality_stats(sliced, v2_boxes),
            "tp6_proxy": _count_in_box_tp6(sliced, v2_boxes),
            "dense": _dense_brief(v2_bt),
        },
    }


def main() -> int:
    bar = sys.argv[1] if len(sys.argv) > 1 else "1H"
    print(f"[compare] loading {bar} …")
    candles = load_or_fetch("XAU-USDT-SWAP", bar, months=14, force=False)
    rec = _load_rec()
    t0 = time.time()
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bar": bar,
        "rec_params": rec,
        "windows": {},
    }
    for months in (1, 3, 6, 12):
        print(f"  window {months}m …")
        out["windows"][f"{months}m"] = run_window(candles, months, rec)

    # light v2 param sweep on 6m for best remaining life + dense score
    end = int(candles[-1][0])
    start = end - 6 * 30 * 24 * 3600 * 1000
    sliced = [c for c in candles if int(c[0]) >= start]
    sweep = []
    for tol in (2.0, 3.0, 5.0):
        for tests in (2, 3):
            for er in (0.40, 0.50, 0.60):
                boxes = scan_boxes_v2(
                    sliced,
                    level_tol=tol,
                    min_tests_each=tests,
                    max_er=er,
                    max_width_pct=float(rec.get("max_width_pct", 2.5)),
                    max_width=float(rec.get("max_width", 50)),
                )
                q = box_quality_stats(sliced, boxes)
                if q["n"] < 3:
                    continue
                bt = run_box_dense(
                    sliced,
                    boxes=boxes,
                    step=float(rec.get("step", 1.0)),
                    take_profit=6.0,
                    lever=float(rec.get("lever", 20.0)),
                    max_lots=int(rec.get("max_lots", 10)),
                    max_width_pct=float(rec.get("max_width_pct", 2.5)),
                    bar_minutes=60,
                ).to_dict()
                sweep.append(
                    {
                        "level_tol": tol,
                        "min_tests_each": tests,
                        "max_er": er,
                        "quality": q,
                        "dense": _dense_brief(bt),
                    }
                )
    # prefer profitable dense score, then longer remaining life
    sweep.sort(
        key=lambda r: (
            r["dense"]["score"],
            r["quality"].get("med_after", 0),
            -r["quality"].get("pct_after_le4", 1),
            r["dense"]["ret_pct"],
        ),
        reverse=True,
    )
    out["v2_sweep_6m_top"] = sweep[:8]
    if sweep:
        best = sweep[0]
        rec_v2 = {
            "detector": "v2",
            "v2_level_tol": best["level_tol"],
            "v2_min_tests": best["min_tests_each"],
            "v2_max_er": best["max_er"],
            "step": float(rec.get("step", 1.0)),
            "take_profit": 6.0,
            "lever": float(rec.get("lever", 20.0)),
            "max_lots": int(rec.get("max_lots", 10)),
            "max_width_pct": float(rec.get("max_width_pct", 2.5)),
            "max_width": float(rec.get("max_width", 50)),
        }
        out["recommend_v2"] = {"params": rec_v2, "dense_6m": best["dense"], "quality_6m": best["quality"]}
        (RUNS / "recommend_box_v2.json").write_text(
            json.dumps(out["recommend_v2"], indent=2), encoding="utf-8"
        )
    out["elapsed_s"] = round(time.time() - t0, 1)

    path = RUNS / "box_v1_v2_compare.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] {path} elapsed={out['elapsed_s']}s")

    # console summary
    for w, block in out["windows"].items():
        if "error" in block:
            print(f"  {w}: {block}")
            continue
        q1, q2 = block["v1"]["quality"], block["v2"]["quality"]
        d1, d2 = block["v1"]["dense"], block["v2"]["dense"]
        print(
            f"  {w}: v1 n={q1['n']} med_after={q1.get('med_after')} "
            f"ret={d1['ret_pct']}% tp={d1['tp_hits']} | "
            f"v2 n={q2['n']} med_after={q2.get('med_after')} "
            f"ret={d2['ret_pct']}% tp={d2['tp_hits']}"
        )
    if sweep:
        best = sweep[0]
        print(
            f"  best v2 6m: tol={best['level_tol']} tests={best['min_tests_each']} "
            f"er={best['max_er']} med_after={best['quality'].get('med_after')} "
            f"score={best['dense']['score']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
