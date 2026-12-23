#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean multi-window retest: baseline crush vs mined refine keys. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import refine_crush_edge as ref  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402

OUT = ROOT / "runs" / "retest_crush_refine_clean.json"
REC = ROOT / "runs" / "recommend_crush_refine_clean.json"

CANDIDATES = [
    ("baseline", {}, 0),
    ("meme_light", {"max_meme_frac": 0.4}, 0),
    ("no_meme", {"max_meme_frac": 0.0}, 0),
    ("min_disp_12", {"min_disp": 0.12}, 0),
    ("min_disp_15", {"min_disp": 0.15}, 0),
    ("skip_mon", {"skip_mon": True}, 0),
    ("skip_tue_weak", {"skip_mon": False}, 0),  # placeholder replaced below
    ("abs_cap_15", {"max_avg_abs": 0.15}, 0),
    ("meme_light+disp15", {"max_meme_frac": 0.4, "min_disp": 0.15}, 0),
    ("meme_light+skip_mon", {"max_meme_frac": 0.4, "skip_mon": True}, 0),
    ("meme_light+abs_cap15", {"max_meme_frac": 0.4, "max_avg_abs": 0.15}, 0),
    ("disp15+skip_mon", {"min_disp": 0.15, "skip_mon": True}, 0),
    ("cool1", {}, 1),
    ("meme_light+cool1", {"max_meme_frac": 0.4}, 1),
]


def skip_tue(d, extra):
    return True


def apply_with_tue(d, extra):
    if extra.get("skip_tue") and d["weekday"] == 1:
        return False
    return ref.apply_extra(d, extra)


def run_with_extra(days, extra, cool_after_loss: int = 0):
    eq = ref.EQ0
    peak = eq
    max_dd = 0.0
    n = wins = skipped = 0
    cool = 0
    for d in days:
        if cool > 0:
            cool -= 1
            skipped += 1
            continue
        if not apply_with_tue(d, extra):
            skipped += 1
            continue
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if cool_after_loss and d["day_pnl"] <= 0:
            cool = cool_after_loss
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "skipped": skipped,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - ref.EQ0, 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - ref.EQ0) / ref.EQ0 * 100, 2),
        "equity1": round(eq, 2),
    }


def eval_recipe(days, name, extra, cool):
    windows = {}
    for d in (30, 60, 90, 180):
        chunk = ref.window(days, d)
        windows[f"{d}d"] = run_with_extra(chunk, extra, cool_after_loss=cool)
    seg_pnls = []
    goods = 0
    for s in range(6):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_with_extra(chunk, extra, cool_after_loss=cool)
        seg_pnls.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    w180 = windows["180d"]
    green = windows["60d"]["pnl"] > 0 and w180["pnl"] > 0
    return {
        "name": name,
        "extra": {**extra, "cool_after_loss": cool},
        "windows": windows,
        "segments": {"green_segs": f"{goods}/{len(seg_pnls)}", "seg_pnls": [round(x, 1) for x in seg_pnls]},
        "green_long": green,
    }


def main() -> int:
    # fix candidates list: replace placeholder with skip_tue
    cands = []
    for name, extra, cool in CANDIDATES:
        if name == "skip_tue_weak":
            cands.append(("skip_tue", {"skip_tue": True}, 0))
        else:
            cands.append((name, extra, cool))

    panel = diag.load_panel()
    all_rows = []
    print(
        f"{'lever':5} {'name':24} {'30pnl':>8} {'30dd':>6} {'60pnl':>8} {'60dd':>6} "
        f"{'90pnl':>8} {'90dd':>6} {'180pnl':>8} {'180dd':>6} {'win':>6} {'segs':>5} n",
        flush=True,
    )
    for lev in (2.0, 3.0):
        days, _ = ref.build_day_trades(panel, lever=lev)
        base180 = None
        for name, extra, cool in cands:
            row = eval_recipe(days, name, extra, cool)
            row["lever"] = lev
            w = row["windows"]
            if name == "baseline":
                base180 = w["180d"]
            d_pnl = round(w["180d"]["pnl"] - base180["pnl"], 2) if base180 else 0.0
            d_dd = round(w["180d"]["dd"] - base180["dd"], 2) if base180 else 0.0
            row["pnl_delta_180"] = d_pnl
            row["dd_delta_180"] = d_dd
            all_rows.append(row)
            print(
                f"{lev:<5.1f} {name:24} "
                f"{w['30d']['pnl']:8.1f} {w['30d']['dd']:6.2f} "
                f"{w['60d']['pnl']:8.1f} {w['60d']['dd']:6.2f} "
                f"{w['90d']['pnl']:8.1f} {w['90d']['dd']:6.2f} "
                f"{w['180d']['pnl']:8.1f} {w['180d']['dd']:6.2f} "
                f"{w['180d']['win']:6.1f} {row['segments']['green_segs']:>5} "
                f"{w['180d']['n']:3d}  Δpnl={d_pnl:+.1f} Δdd={d_dd:+.2f}",
                flush=True,
            )

    # pick best @2x: green segs + prefer dd cut with pnl>=85% baseline
    lev2 = [r for r in all_rows if r["lever"] == 2.0]
    base = next(r for r in lev2 if r["name"] == "baseline")
    bp = base["windows"]["180d"]["pnl"]
    bd = base["windows"]["180d"]["dd"]

    def ok(r):
        w = r["windows"]["180d"]
        segs = r["segments"]["green_segs"]
        a, b = segs.split("/")
        return r["green_long"] and a == b and w["pnl"] > 0

    stable = [r for r in lev2 if ok(r)]
    cut_dd = [
        r
        for r in stable
        if r["windows"]["180d"]["dd"] < bd and r["windows"]["180d"]["pnl"] >= bp * 0.85
    ]
    cut_dd.sort(key=lambda r: (r["windows"]["180d"]["dd"], -r["windows"]["180d"]["pnl"]))
    boost = [
        r
        for r in stable
        if r["windows"]["180d"]["pnl"] > bp and r["windows"]["180d"]["dd"] <= bd + 2
    ]
    boost.sort(key=lambda r: -r["windows"]["180d"]["pnl"])
    # score: pnl - 2.2*dd + bonuses
    for r in lev2:
        w = r["windows"]["180d"]
        score = w["pnl"] - 2.2 * w["dd"]
        if w["dd"] < bd:
            score += 40
        if w["pnl"] >= bp * 0.9:
            score += 30
        if ok(r):
            score += 50
        r["score"] = round(score, 2)
    ranked = sorted(lev2, key=lambda r: r["score"], reverse=True)

    best = cut_dd[0] if cut_dd else ranked[0]
    report = {
        "live": False,
        "equity0": ref.EQ0,
        "base_gates": ref.BASE_GATES,
        "top_n": ref.TOP_N,
        "results": all_rows,
        "ranked_2x": [
            {
                "name": r["name"],
                "score": r["score"],
                "180": r["windows"]["180d"],
                "Δpnl": r["pnl_delta_180"],
                "Δdd": r["dd_delta_180"],
                "segs": r["segments"],
            }
            for r in ranked
        ],
        "best_cut_dd_pnl85": {
            "name": cut_dd[0]["name"],
            "extra": cut_dd[0]["extra"],
            "windows": cut_dd[0]["windows"],
            "segments": cut_dd[0]["segments"],
            "Δpnl": cut_dd[0]["pnl_delta_180"],
            "Δdd": cut_dd[0]["dd_delta_180"],
        }
        if cut_dd
        else None,
        "best_boost_pnl": {
            "name": boost[0]["name"],
            "extra": boost[0]["extra"],
            "windows": boost[0]["windows"],
            "Δpnl": boost[0]["pnl_delta_180"],
            "Δdd": boost[0]["dd_delta_180"],
        }
        if boost
        else None,
        "recommend": {
            "name": best["name"],
            "extra": best["extra"],
            "lever": 2.0,
            "windows": best["windows"],
            "segments": best["segments"],
            "Δpnl": best["pnl_delta_180"],
            "Δdd": best["dd_delta_180"],
            "vs_baseline": {
                "baseline_180": base["windows"]["180d"],
                "candidate_180": best["windows"]["180d"],
            },
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(json.dumps(report["recommend"], ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== RECOMMEND ===", flush=True)
    print(json.dumps(report["recommend"], ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
