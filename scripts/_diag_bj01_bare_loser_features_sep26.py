# -*- coding: utf-8 -*-
"""Sep26: loser features on UNFILTERED bj01 board (bare + carry + h1div).

Rebuilds full side-pool features from maps for every entry (not pick-log scraps).
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
from _bt_diag_bj01_double_skip_features import (  # noqa: E402
    BJ01_MIN_ABS,
    BJ01_SCAN_N,
    BJ01_TURN_THR,
    RANK_H,
    _bj01_pool,
    _enrich_trades,
)

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
TAG = "A_bj01_c1h1_bare"
OUT = FLOW / "F_diag_bj01_bare_loser_features_sep26.json"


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


def main() -> None:
    # gates align overnight D
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.02, max_abs_ret=0.0)
    keep = ovn._ms(ovn._win(LAB)[1])
    last = ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    print("load panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    trades = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))
    rows = _enrich_trades(maps, trades, LAB)
    print(f"enriched {len(rows)}/{len(trades)}", flush=True)

    losers = [r for r in rows if float(r["pnl"]) < 0]
    winners = [r for r in rows if float(r["pnl"]) >= 0]

    feat_keys = [
        "ar",
        "turn_abs",
        "score",
        "vol",
        "vol_log",
        "pool_rank",
        "vol_rank",
        "score_share5",
        "ar_vs_med",
        "ar_vs_max",
        "turn_vs_med",
        "hold_h",
    ]

    def contrast(key: str) -> dict:
        return {
            "loser": _summ([float(r[key]) for r in losers if r.get(key) is not None]),
            "winner": _summ([float(r[key]) for r in winners if r.get(key) is not None]),
        }

    by_rank: dict[str, list] = defaultdict(lambda: [0, 0.0, 0])
    for r in rows:
        k = f"r{int(r['pool_rank'])}"
        by_rank[k][0] += 1
        by_rank[k][1] += float(r["pnl"])
        by_rank[k][2] += int(float(r["pnl"]) < 0)

    def by_cat(group: list[dict], key: str) -> dict:
        d: dict[str, list] = defaultdict(lambda: [0, 0.0])
        for r in group:
            kk = str(r.get(key) or "?")
            d[kk][0] += 1
            d[kk][1] += float(r["pnl"])
        return {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(d.items(), key=lambda x: x[1][1])
        }

    def screen(name: str, pred) -> dict:
        tb = [r for r in losers if pred(r)]
        fs = [r for r in winners if pred(r)]
        return {
            "rule": name,
            "catch_losers_n": len(tb),
            "catch_losers_pnl": round(sum(r["pnl"] for r in tb), 1),
            "false_skip_n": len(fs),
            "false_skip_pnl": round(sum(r["pnl"] for r in fs), 1),
            # positive = avoiding losers helps more than missing winners
            "net_if_skip": round(-sum(r["pnl"] for r in tb) - sum(r["pnl"] for r in fs), 1),
        }

    # vol median of all enriched
    vols = [float(r["vol"]) for r in rows if r.get("vol")]
    vol_med = median(vols) if vols else 0.0
    ar_med = median([float(r["ar"]) for r in rows]) if rows else 0.0

    screens = [
        screen("pool_rank==0 (extreme)", lambda r: int(r["pool_rank"]) == 0),
        screen("pool_rank<=1", lambda r: int(r["pool_rank"]) <= 1),
        screen("pool_rank>=5", lambda r: int(r["pool_rank"]) >= 5),
        screen("ar>=0.15", lambda r: float(r["ar"]) >= 0.15),
        screen("ar>=0.10", lambda r: float(r["ar"]) >= 0.10),
        screen("ar<0.05 mild", lambda r: float(r["ar"]) < 0.05),
        screen("ar<med", lambda r: float(r["ar"]) < ar_med),
        screen("vol<thicker med", lambda r: float(r["vol"]) < vol_med),
        screen("vol_rank bottom half", lambda r: int(r["vol_rank"]) >= max(1, BJ01_SCAN_N // 2)),
        screen("vol_rank>=10 thinish", lambda r: int(r["vol_rank"]) >= 10),
        screen("score_share5<0.15", lambda r: float(r.get("score_share5") or 0) < 0.15),
        screen("ar_vs_med<0.8", lambda r: (r.get("ar_vs_med") or 1) < 0.8),
        screen("turn_abs<0.01", lambda r: float(r["turn_abs"]) < 0.01),
        screen("long", lambda r: str(r["side"]) == "long"),
        screen("short", lambda r: str(r["side"]) == "short"),
        screen("bj_h==0", lambda r: int(r.get("bj_h") or -1) == 0),
        screen("bj_h==1", lambda r: int(r.get("bj_h") or -1) == 1),
        screen("exit sl", lambda r: str(r["reason"]) == "sl"),
        screen("exit div", lambda r: str(r["reason"]) == "div_exit"),
        screen("exit carry", lambda r: str(r["reason"]) == "bj_carry_1h_flat"),
        screen("hold>=2h", lambda r: float(r.get("hold_h") or 0) >= 2),
        screen("hold<0.5h", lambda r: float(r.get("hold_h") or 0) < 0.5),
    ]

    # also: among FULL pool top20 each wave, which ranks get entered & lose
    # (coverage of board without filter)
    worst = sorted(losers, key=lambda r: r["pnl"])[:20]
    worst_out = [
        {
            "day": r.get("day"),
            "inst": r["inst"],
            "side": r["side"],
            "reason": r["reason"],
            "pnl": round(r["pnl"], 1),
            "ar": round(r["ar"], 4),
            "turn": round(r["turn"], 4),
            "vol": round(r["vol"], 0),
            "pool_rank": r["pool_rank"],
            "vol_rank": r["vol_rank"],
            "score_share5": round(float(r.get("score_share5") or 0), 3),
            "hold_h": r.get("hold_h"),
            "bj_h": r.get("bj_h"),
        }
        for r in worst
    ]

    payload = {
        "note": (
            "UNFILTERED board analysis: trades from bare+carry+h1div Sep26; "
            "features rebuilt from full side-pool (scan80), no mild_thin/head skip bias."
        ),
        "tag": TAG,
        "n_trades_raw": len(trades),
        "n_enriched": len(rows),
        "n_losers": len(losers),
        "n_winners": len(winners),
        "pnl_losers": round(sum(r["pnl"] for r in losers), 1),
        "pnl_winners": round(sum(r["pnl"] for r in winners), 1),
        "vol_med": round(vol_med, 0),
        "ar_med": round(ar_med, 4),
        "loser_by_reason": by_cat(losers, "reason"),
        "loser_by_side": by_cat(losers, "side"),
        "feature_contrast": {k: contrast(k) for k in feat_keys},
        "pool_rank_ladder": {
            k: {
                "n": v[0],
                "pnl": round(v[1], 1),
                "n_loss": v[2],
                "wr": round(1 - v[2] / max(1, v[0]), 3),
            }
            for k, v in sorted(by_rank.items(), key=lambda x: int(x[0][1:]))
        },
        "skip_screens_net": sorted(screens, key=lambda x: -x["net_if_skip"]),
        "worst_losers": worst_out,
        "takeaway_hint": (
            "Prefer screens with high catch_losers_pnl and low false_skip_pnl. "
            "Exit-tagged screens are diagnosis not entry filters. "
            "Entry filters must beat false-skip trail."
        ),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("=== contrast (loser vs winner p50) ===", flush=True)
    for k, v in payload["feature_contrast"].items():
        lp = (v["loser"] or {}).get("p50")
        wp = (v["winner"] or {}).get("p50")
        print(f"  {k}: L_p50={lp} W_p50={wp}", flush=True)
    print("=== pool_rank ladder ===", flush=True)
    for k, v in payload["pool_rank_ladder"].items():
        print(f"  {k}: n={v['n']} pnl={v['pnl']} wr={v['wr']}", flush=True)
    print("=== top entry screens (excl exit-only) ===", flush=True)
    for s in payload["skip_screens_net"]:
        if s["rule"].startswith("exit "):
            continue
        print(s, flush=True)
        if s is payload["skip_screens_net"][10]:
            break
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
