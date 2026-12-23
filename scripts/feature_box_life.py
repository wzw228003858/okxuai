#!/usr/bin/env python3
"""Find features at detect_i that correlate with remaining box life."""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import (  # noqa: E402
    _atr,
    _mid_crosses,
    _near,
    _window_er,
    find_swings,
    scan_boxes_v2,
    swing_has_rejection,
)
from okxuai.history import load_or_fetch  # noqa: E402


def corr(xs, ys):
    n = len(xs)
    if n < 5:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den if den else 0.0


def main() -> int:
    candles_all = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    end = int(candles_all[-1][0])
    start = end - 365 * 24 * 3600 * 1000
    candles = [c for c in candles_all if int(c[0]) >= start]

    boxes = scan_boxes_v2(
        candles,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=False,
        observe_bars=0,
        min_pred_life=0,
    )

    feats = {
        "after": [],
        "er": [],
        "atr_ratio": [],
        "crosses": [],
        "age": [],
        "width": [],
        "dist_edge_pct": [],  # how close close is to nearest edge
        "rej_min": [],
        "inside_buf": [],  # room to edge / width
        "recent_range_vs_width": [],
        "close_pos": [],  # 0=low 1=high
    }
    tagged = []
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        after = max(0, b.end_i - det)
        res, sup = b.init_high or b.high, b.init_low or b.low
        width = max(res - sup, 1e-6)
        mid = (res + sup) / 2
        er = _window_er(candles, b.start_i, det)
        atr_s = _atr(candles, det, 6)
        atr_l = _atr(candles, det, 24)
        atr_ratio = atr_s / atr_l if atr_l > 1e-9 else 1.0
        crosses = _mid_crosses(candles, b.start_i, det, mid)
        age = det - b.start_i
        c = float(candles[det][4])
        dist_edge = min(res - c, c - sup) / width
        close_pos = (c - sup) / width
        # recent 4-bar range vs width
        w4 = candles[max(0, det - 4) : det]
        if w4:
            rh = max(float(x[2]) for x in w4)
            rl = min(float(x[3]) for x in w4)
            rr = (rh - rl) / width
        else:
            rr = 1.0
        swings = find_swings(candles, end_i=det + 1)[-12:]
        res_sw = [s for s in swings if s.kind == "H" and _near(s.price, res, 8)]
        sup_sw = [s for s in swings if s.kind == "L" and _near(s.price, sup, 8)]
        rej_r = sum(1 for s in res_sw if swing_has_rejection(candles, s, level=res, tol=8))
        rej_s = sum(1 for s in sup_sw if swing_has_rejection(candles, s, level=sup, tol=8))
        row = {
            "after": after,
            "er": er,
            "atr_ratio": atr_ratio,
            "crosses": crosses,
            "age": age,
            "width": width,
            "dist_edge_pct": dist_edge,
            "rej_min": min(rej_r, rej_s),
            "inside_buf": dist_edge,
            "recent_range_vs_width": rr,
            "close_pos": close_pos,
            "box": b,
        }
        tagged.append(row)
        for k in feats:
            if k != "after":
                feats[k].append(row[k])
        feats["after"].append(after)

    print("feature corr with remaining life:")
    for k in feats:
        if k == "after":
            continue
        print(f"  {k:24s} {corr(feats[k], feats['after']):+.3f}")

    # try rule filters that lift med_after and keep ret
    rules = []

    def eval_rule(name, pred):
        keep = [t["box"] for t in tagged if pred(t) and t["width"] >= 20]
        if len(keep) < 8:
            return
        afters = sorted(t["after"] for t in tagged if pred(t) and t["width"] >= 20)
        d = run_box_dense(
            candles,
            boxes=keep,
            step=1,
            take_profit=10,
            lever=20,
            max_lots=5,
            edge_frac=0.35,
            fee_rate=0.0002,
            margin=100,
            bar_minutes=60,
        ).to_dict()
        rules.append(
            {
                "name": name,
                "n": len(keep),
                "med_after": afters[len(afters) // 2],
                "pct_le4": round(sum(1 for a in afters if a <= 4) / len(afters), 3),
                "ret": round(d["ret_pct"], 2),
                "dd": round(d["max_dd_pct"], 2),
                "score": round(d["score"], 3),
            }
        )

    eval_rule("baseline_w20", lambda t: True)
    eval_rule("er<=0.30", lambda t: t["er"] <= 0.30)
    eval_rule("atr_ratio<=0.85", lambda t: t["atr_ratio"] <= 0.85)
    eval_rule("dist_edge>=0.25", lambda t: t["dist_edge_pct"] >= 0.25)
    eval_rule("recent_rr<=0.55", lambda t: t["recent_range_vs_width"] <= 0.55)
    eval_rule("crosses>=4", lambda t: t["crosses"] >= 4)
    eval_rule("age>=16", lambda t: t["age"] >= 16)
    eval_rule("rej_min>=2", lambda t: t["rej_min"] >= 2)
    eval_rule(
        "combo_soft",
        lambda t: t["er"] <= 0.35
        and t["dist_edge_pct"] >= 0.20
        and t["recent_range_vs_width"] <= 0.65,
    )
    eval_rule(
        "combo_hard",
        lambda t: t["er"] <= 0.30
        and t["atr_ratio"] <= 0.90
        and t["dist_edge_pct"] >= 0.22
        and t["recent_range_vs_width"] <= 0.55
        and t["crosses"] >= 3,
    )
    eval_rule(
        "combo_mid",
        lambda t: t["er"] <= 0.32
        and t["dist_edge_pct"] >= 0.18
        and t["recent_range_vs_width"] <= 0.60
        and t["rej_min"] >= 1,
    )

    rules.sort(key=lambda r: (r["score"], r["ret"]), reverse=True)
    print("\nrules:")
    for r in rules:
        print(r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
