#!/usr/bin/env python3
"""Calibrate predict_remaining_life vs actual remaining bars; trade by threshold."""
from __future__ import annotations

import json
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box_dense import run_box_dense  # noqa: E402
from okxuai.box_v2 import (  # noqa: E402
    _near,
    find_swings,
    predict_remaining_life,
    scan_boxes_v2,
    swing_has_rejection,
)
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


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
        min_reject_each=0,
        observe_bars=0,
        min_pred_life=0,
    )
    pairs = []
    for b in boxes:
        det = b.detect_i if b.detect_i >= 0 else b.start_i
        after = max(0, b.end_i - det)
        swings = find_swings(candles, end_i=det + 1)
        recent = swings[-12:]
        res = b.init_high or b.high
        sup = b.init_low or b.low
        res_sw = [s for s in recent if s.kind == "H" and _near(s.price, res, 8)]
        sup_sw = [s for s in recent if s.kind == "L" and _near(s.price, sup, 8)]
        rej_r = sum(1 for s in res_sw if swing_has_rejection(candles, s, level=res, tol=8))
        rej_s = sum(1 for s in sup_sw if swing_has_rejection(candles, s, level=sup, tol=8))
        pred = predict_remaining_life(
            candles,
            start_i=b.start_i,
            i=det,
            res=res,
            sup=sup,
            n_rej_res=rej_r,
            n_rej_sup=rej_s,
            n_tests_res=len(res_sw),
            n_tests_sup=len(sup_sw),
        )
        pairs.append({"pred": pred, "after": after, "width": b.width, "box": b})

    preds = [p["pred"] for p in pairs]
    acts = [p["after"] for p in pairs]
    mp, ma = st.mean(preds), st.mean(acts)
    num = sum((p - mp) * (a - ma) for p, a in zip(preds, acts))
    den = (sum((p - mp) ** 2 for p in preds) * sum((a - ma) ** 2 for a in acts)) ** 0.5
    corr = num / den if den else 0.0
    print("n", len(pairs), "corr", round(corr, 3))

    buckets = []
    for thr in [0, 8, 10, 12, 14, 16, 18, 20, 22]:
        sub = [p for p in pairs if p["pred"] >= thr]
        if len(sub) < 5:
            continue
        afters = sorted(x["after"] for x in sub)
        short = sum(1 for a in afters if a <= 4) / len(afters)
        buckets.append(
            {
                "thr": thr,
                "n": len(sub),
                "med_after": afters[len(afters) // 2],
                "pct_le4": round(short, 3),
            }
        )
        print("bucket", buckets[-1])

    trades = []
    for thr in [0, 10, 12, 14, 16, 18, 20]:
        keep = [p["box"] for p in pairs if p["pred"] >= thr and p["width"] >= 20]
        if len(keep) < 5:
            continue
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
        row = {
            "thr": thr,
            "n": len(keep),
            "ret": round(d["ret_pct"], 2),
            "dd": round(d["max_dd_pct"], 2),
            "score": round(d["score"], 3),
            "tp": d["tp_hits"],
            "sl": d["sl_hits"],
        }
        trades.append(row)
        print("trade", row)

    # also: reject-only filter without life score
    boxes_rej = scan_boxes_v2(
        candles,
        level_tol=8,
        min_tests_each=3,
        max_er=0.4,
        max_width_pct=2.5,
        max_width=50,
        require_reject=True,
        min_reject_each=2,
        observe_bars=3,
        min_pred_life=14,
    )
    keep = [b for b in boxes_rej if b.width >= 20]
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
    print(
        "combo reject+obs3+life14",
        len(keep),
        round(d["ret_pct"], 2),
        round(d["max_dd_pct"], 2),
        round(d["score"], 3),
    )

    out = {"corr": corr, "buckets": buckets, "trades": trades}
    (RUNS / "box_life_calibration.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
