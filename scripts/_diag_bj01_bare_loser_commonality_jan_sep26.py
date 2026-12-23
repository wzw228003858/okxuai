# -*- coding: utf-8 -*-
"""1–9 bare: true-loser vs false-skip commonality (NOT rank-based).

Goal: find entry-time feature combinations that catch losers without
eating trail winners. Rank is reported only as a foil, not a strategy.
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import median

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import retest_F_live_now as bt  # noqa: E402
from _bt_diag_bj01_double_skip_features import _enrich_trades  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_c1h1_bare"
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
OUT = FLOW / "F_diag_bj01_bare_loser_commonality_jan_sep26.json"


def _pct(xs: list[float], q: float) -> float:
    ys = sorted(xs)
    if not ys:
        return float("nan")
    if len(ys) == 1:
        return ys[0]
    i = (len(ys) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    if lo == hi:
        return ys[lo]
    t = i - lo
    return ys[lo] * (1 - t) + ys[hi] * t


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean": round(sum(xs) / len(xs), 4),
        "p25": round(_pct(xs, 0.25), 4),
        "p50": round(_pct(xs, 0.5), 4),
        "p75": round(_pct(xs, 0.75), 4),
    }


def _load_trades() -> list[dict]:
    out: list[dict] = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if p.exists():
            out.extend(json.loads(p.read_text(encoding="utf-8")))
    return out


def _screen(name: str, losers: list, winners: list, pred) -> dict:
    tb = [r for r in losers if pred(r)]
    fs = [r for r in winners if pred(r)]
    catch_pnl = sum(float(r["pnl"]) for r in tb)
    false_pnl = sum(float(r["pnl"]) for r in fs)
    return {
        "rule": name,
        "catch_losers_n": len(tb),
        "catch_losers_pnl": round(catch_pnl, 1),
        "false_skip_n": len(fs),
        "false_skip_pnl": round(false_pnl, 1),
        # recover losers by not taking them, but lose winner pnl
        "net_if_skip": round(-catch_pnl - false_pnl, 1),
        "precision_n": round(len(tb) / max(1, len(tb) + len(fs)), 3),
        "recall_losers": round(len(tb) / max(1, len(losers)), 3),
    }


def main() -> None:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.02, max_abs_ret=0.0)
    raw = _load_trades()
    print(f"load panel enrich n={len(raw)}…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    rows = _enrich_trades(maps, raw, "jan_sep26")
    print(f"enriched {len(rows)}/{len(raw)}", flush=True)

    losers = [r for r in rows if float(r["pnl"]) < 0]
    winners = [r for r in rows if float(r["pnl"]) >= 0]
    # Exit-segment losers (commonality may differ)
    by_exit = defaultdict(list)
    for r in losers:
        by_exit[str(r.get("reason") or "?")].append(r)

    # Global medians on all entries
    ar_med = median([float(r["ar"]) for r in rows])
    vol_med = median([float(r["vol"]) for r in rows])
    turn_med = median([float(r["turn_abs"]) for r in rows])
    share_med = median([float(r.get("score_share5") or 0) for r in rows])
    hold_med = median([float(r.get("hold_h") or 0) for r in rows])

    # Per-exit contrast: SL losers vs trail winners (main money path)
    trail_w = [r for r in winners if str(r.get("reason")) == "trail"]
    sl_l = by_exit.get("sl", [])
    div_l = by_exit.get("div_exit", [])
    carry_l = by_exit.get("bj_carry_1h_flat", [])

    feat_keys = [
        "ar",
        "turn_abs",
        "score",
        "vol",
        "vol_log",
        "score_share5",
        "ar_vs_med",
        "ar_vs_max",
        "turn_vs_med",
        "hold_h",
        "pool_rank",  # foil only
        "vol_rank",
    ]

    def contrast(a: list, b: list) -> dict:
        out = {}
        for k in feat_keys:
            out[k] = {
                "A": _summ([float(r[k]) for r in a if r.get(k) is not None]),
                "B": _summ([float(r[k]) for r in b if r.get(k) is not None]),
            }
        return out

    # Atomic predicates (entry-time only — hold_h is post-entry, labeled separately)
    atoms = {
        "ar<med": lambda r: float(r["ar"]) < ar_med,
        "ar<p25_all": lambda r: float(r["ar"]) < _pct([float(x["ar"]) for x in rows], 0.25),
        "ar>=p75_all": lambda r: float(r["ar"]) >= _pct([float(x["ar"]) for x in rows], 0.75),
        "vol<med": lambda r: float(r["vol"]) < vol_med,
        "vol<p25": lambda r: float(r["vol"]) < _pct([float(x["vol"]) for x in rows], 0.25),
        "turn<med": lambda r: float(r["turn_abs"]) < turn_med,
        "turn<p25": lambda r: float(r["turn_abs"]) < _pct([float(x["turn_abs"]) for x in rows], 0.25),
        "share<med": lambda r: float(r.get("score_share5") or 0) < share_med,
        "share<0.15": lambda r: float(r.get("score_share5") or 0) < 0.15,
        "share<0.20": lambda r: float(r.get("score_share5") or 0) < 0.20,
        "ar_vs_max<0.7": lambda r: float(r.get("ar_vs_max") or 1) < 0.7,
        "ar_vs_max<0.5": lambda r: float(r.get("ar_vs_max") or 1) < 0.5,
        "long": lambda r: str(r["side"]) == "long",
        "short": lambda r: str(r["side"]) == "short",
        "bj_h==1": lambda r: int(r.get("bj_h") or -1) == 1,
        # foil
        "pool_rank>=2": lambda r: int(r["pool_rank"]) >= 2,
        "pool_rank==0": lambda r: int(r["pool_rank"]) == 0,
        # post-entry (diagnosis only — not an entry filter)
        "hold>=2h": lambda r: float(r.get("hold_h") or 0) >= 2,
        "hold>=4h": lambda r: float(r.get("hold_h") or 0) >= 4,
    }

    single = [_screen(n, losers, winners, p) for n, p in atoms.items()]
    single.sort(key=lambda x: -x["net_if_skip"])

    # AND combos of 2–3 entry-only atoms (exclude hold / rank foils from auto combo
    # except we still allow mild+thin style: ar+vol)
    entry_atoms = {
        k: v
        for k, v in atoms.items()
        if not k.startswith("hold") and not k.startswith("pool_rank")
    }
    combos: list[dict] = []
    names = list(entry_atoms.keys())
    for r in (2, 3):
        for ns in combinations(names, r):
            preds = [entry_atoms[n] for n in ns]

            def pred(row, _ps=preds):
                return all(p(row) for p in _ps)

            s = _screen("+".join(ns), losers, winners, pred)
            # keep only non-trivial coverage
            if s["catch_losers_n"] >= 20 and s["false_skip_n"] >= 5:
                combos.append(s)
    combos.sort(key=lambda x: -x["net_if_skip"])

    # Same screens but only against SL losers vs trail winners (selection for hard losses)
    sl_vs_trail = [
        _screen(n, sl_l, trail_w, p)
        for n, p in entry_atoms.items()
    ]
    sl_vs_trail.sort(key=lambda x: -x["net_if_skip"])

    # Multi-feature: mild AND thin (the mild_thin story) vs thick extreme
    mild_thin = _screen(
        "ar<med AND vol<med",
        losers,
        winners,
        lambda r: float(r["ar"]) < ar_med and float(r["vol"]) < vol_med,
    )
    weak_share_mild = _screen(
        "share<0.15 AND ar<med",
        losers,
        winners,
        lambda r: float(r.get("score_share5") or 0) < 0.15 and float(r["ar"]) < ar_med,
    )

    # Exit-path commonality: among losers, what predicts SL vs trail-path survivors
    # Compare SL losers entry feats vs trail winners
    payload = {
        "note": (
            "Commonality of true losers vs false-skip (winners), bare+c1h1 jan–sep. "
            "NOT a rank strategy. hold_* screens are exit/path diagnosis only."
        ),
        "n_enriched": len(rows),
        "n_losers": len(losers),
        "n_winners": len(winners),
        "n_trail_winners": len(trail_w),
        "anchors": {
            "ar_med": round(ar_med, 4),
            "vol_med": round(vol_med, 0),
            "turn_med": round(turn_med, 4),
            "share_med": round(share_med, 4),
            "hold_med": round(hold_med, 4),
        },
        "loser_by_reason": {
            k: {"n": len(v), "pnl": round(sum(float(x["pnl"]) for x in v), 1)}
            for k, v in sorted(by_exit.items(), key=lambda kv: sum(float(x["pnl"]) for x in kv[1]))
        },
        "contrast_all_loser_vs_winner": contrast(losers, winners),
        "contrast_sl_vs_trail": contrast(sl_l, trail_w),
        "contrast_div_vs_trail": contrast(div_l, trail_w),
        "contrast_carry_vs_trail": contrast(carry_l, trail_w),
        "single_screens": single,
        "combo_top20": combos[:20],
        "sl_vs_trail_screens": sl_vs_trail[:15],
        "spotlight": {
            "mild_and_thin": mild_thin,
            "weak_share_and_mild": weak_share_mild,
            "rank_foil_r0": next(s for s in single if s["rule"] == "pool_rank==0"),
            "rank_foil_r2plus": next(s for s in single if s["rule"] == "pool_rank>=2"),
        },
        "takeaway": (
            "Prefer rules with high catch_losers_pnl, low false_skip_pnl, "
            "precision_n not tiny. If best nets are hold_* or exit-tagged, "
            "problem is path/exit not entry list. Rank foils included for contrast only."
        ),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== SL vs trail contrast p50 ===", flush=True)
    for k, v in payload["contrast_sl_vs_trail"].items():
        print(f"  {k}: SL={v['A'].get('p50')} trailW={v['B'].get('p50')}", flush=True)
    print("=== top entry singles (excl hold) ===", flush=True)
    n = 0
    for s in single:
        if s["rule"].startswith("hold"):
            continue
        print(s, flush=True)
        n += 1
        if n >= 12:
            break
    print("=== top AND combos ===", flush=True)
    for s in combos[:10]:
        print(s, flush=True)
    print("=== spotlight ===", flush=True)
    for k, v in payload["spotlight"].items():
        print(k, v, flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
