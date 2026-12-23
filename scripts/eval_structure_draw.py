#!/usr/bin/env python3
"""Eval: 窗体 vs 通道 classification quality on recent XAU 1H bars.

Heuristics (not labels):
- grind window → should be channel (not horizontal dense)
- sideways (low ER, small drift) → should be dense (not channel)
- channel rails must contain tip close
- dense must touch both edges

Writes runs/structure_eval_latest.json and prints a scorecard.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import ensure_candles  # noqa: E402
from okxuai.structure import set_dense_thresholds  # noqa: E402
from okxuai.structure_detect import (  # noqa: E402
    _soft_channel,
    _tip_provisional,
    _window_er,
    _window_is_directional_grind,
    _dense_both_edges_ok,
    discover,
)


def _load_thresholds() -> None:
    rec_path = ROOT / "runs" / "recommend_structure.json"
    if rec_path.exists():
        rec = json.loads(rec_path.read_text(encoding="utf-8")).get("params") or {}
        set_dense_thresholds(tight_max=rec.get("tight_max"), mid_max=rec.get("mid_max"))


def main() -> int:
    _load_thresholds()
    rows = ensure_candles("XAU-USDT-SWAP", "1H", limit=240)
    i_end = len(rows) - 1
    stats = {
        "n": 0,
        "grind": 0,
        "sideways": 0,
        "dense_on_grind": 0,
        "channel_on_sideways": 0,
        "tip_channel": 0,
        "tip_dense": 0,
        "tip_other": 0,
        "channel_miss_tip": 0,
        "dense_one_edge": 0,
        "soft_channel_hit": 0,
        "examples": [],
    }
    step = 3
    look = 20
    for j in range(max(look + 5, 60), i_end + 1, step):
        start = j - look
        hi = max(float(rows[k][2]) for k in range(start, j + 1))
        lo = min(float(rows[k][3]) for k in range(start, j + 1))
        w = max(hi - lo, 1.0)
        er = _window_er(rows, start, j + 1)
        drift = abs(float(rows[j][4]) - float(rows[start][4]))
        grind, gwhy = _window_is_directional_grind(rows, start, j, width=w)
        sideways = (not grind) and er < 0.18 and drift < max(w * 0.22, 6.0)

        tip = _tip_provisional(rows, j, use_15m=False)
        soft = _soft_channel(rows, j, use_15m=False, lookback=16, tip_mode=True)
        stats["n"] += 1
        if grind:
            stats["grind"] += 1
        if sideways:
            stats["sideways"] += 1
        if tip.kind.is_channel:
            stats["tip_channel"] += 1
        elif tip.kind.is_dense:
            stats["tip_dense"] += 1
        else:
            stats["tip_other"] += 1
        if soft is not None and soft.kind.is_channel:
            stats["soft_channel_hit"] += 1

        if grind and tip.kind.is_dense:
            stats["dense_on_grind"] += 1
            if len(stats["examples"]) < 8:
                stats["examples"].append(
                    {
                        "i": j,
                        "bad": "dense_on_grind",
                        "kind": tip.kind.value,
                        "note": (tip.note or "")[:100],
                        "gwhy": gwhy,
                        "last": float(rows[j][4]),
                        "lo": tip.pred_low,
                        "hi": tip.pred_high,
                    }
                )
        # channel_on_sideways: only if tip's own formation window is also sideways
        tip_sideways = sideways
        if tip.kind.is_channel and tip.start_i >= 0:
            ts = max(0, tip.start_i)
            thi = max(float(rows[k][2]) for k in range(ts, j + 1))
            tlo = min(float(rows[k][3]) for k in range(ts, j + 1))
            tw = max(thi - tlo, 1.0)
            tip_grind, _ = _window_is_directional_grind(rows, ts, j, width=tw)
            ter = _window_er(rows, ts, j + 1)
            tdrift = abs(float(rows[j][4]) - float(rows[ts][4]))
            tip_sideways = (not tip_grind) and ter < 0.18 and tdrift < max(tw * 0.22, 6.0)
        if tip_sideways and tip.kind.is_channel:
            stats["channel_on_sideways"] += 1
            if len(stats["examples"]) < 8:
                stats["examples"].append(
                    {
                        "i": j,
                        "bad": "channel_on_sideways",
                        "kind": tip.kind.value,
                        "note": (tip.note or "")[:100],
                        "er": round(er, 3),
                        "drift": round(drift, 1),
                    }
                )

        if tip.kind.is_channel and tip.anchor_i >= 0:
            blo, bhi = tip.bounds_at(j)
            px = float(rows[j][4])
            if px < blo - 1.0 or px > bhi + 1.0:
                stats["channel_miss_tip"] += 1
        if tip.kind.is_dense:
            ok_e, _ = _dense_both_edges_ok(
                rows, max(0, tip.start_i), j, float(tip.pred_low), float(tip.pred_high), min_each=1
            )
            if not ok_e:
                stats["dense_one_edge"] += 1

    # tip now
    tip_now = _tip_provisional(rows, i_end, use_15m=False)
    disc = discover(rows, allow_soft=True, use_15m_assist=False)
    stats["tip_now"] = {
        "kind": tip_now.kind.value,
        "lo": tip_now.pred_low,
        "hi": tip_now.pred_high,
        "slope": tip_now.slope_low,
        "note": (tip_now.note or "")[:120],
    }
    stats["discover_now"] = {
        "kind": disc.kind.value,
        "lo": disc.pred_low,
        "hi": disc.pred_high,
        "slope": disc.slope_low,
        "note": (disc.note or "")[:120],
    }

    n = max(stats["n"], 1)
    # score: penalize misclass heavily
    score = 1.0
    score -= 0.55 * (stats["dense_on_grind"] / n)
    score -= 0.35 * (stats["channel_on_sideways"] / n)
    score -= 0.25 * (stats["channel_miss_tip"] / n)
    score -= 0.15 * (stats["dense_one_edge"] / n)
    stats["score"] = round(max(0.0, score), 4)
    stats["dense_on_grind_pct"] = round(stats["dense_on_grind"] / n, 4)
    stats["channel_on_sideways_pct"] = round(stats["channel_on_sideways"] / n, 4)
    stats["soft_channel_hit_pct"] = round(stats["soft_channel_hit"] / n, 4)
    stats["ts"] = time.time()

    out = ROOT / "runs" / "structure_eval_latest.json"
    out.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: stats[k] for k in (
        "n", "score", "dense_on_grind", "dense_on_grind_pct",
        "channel_on_sideways", "channel_on_sideways_pct",
        "channel_miss_tip", "dense_one_edge", "soft_channel_hit_pct",
        "tip_channel", "tip_dense", "tip_now", "discover_now",
    )}, ensure_ascii=False, indent=2))
    # fail CI-ish if dense-on-grind still common
    return 0 if stats["dense_on_grind_pct"] <= 0.08 else 1


if __name__ == "__main__":
    raise SystemExit(main())
