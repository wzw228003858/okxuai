#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Finalize ETH stable-freq pick: find ge3/5/8pd long-green and dump recommend."""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_stable_freq.json"
REC = ROOT / "runs" / "recommend_eth_stable_freq.json"

eng.CT = 0.1
EQ = 500.0
WINDOWS = (14, 30, 60, 180, 365)


def bias_fn(kind: str, rows):
    if kind == "none":
        return cmp.bias_none(rows)
    if kind == "15m":
        return cmp.bias_ema_regime(rows, 15)
    if kind == "1h":
        return cmp.bias_ema_regime(rows, 60)
    if kind == "15m_chop":
        return cmp.bias_ema_regime_skip_chop(rows, 15, adx_min=18, mode="flat")
    raise KeyError(kind)


def segment_stats(all_rows, params, bias_kind, n_seg=12):
    goods = 0
    segs = []
    for s in range(n_seg):
        lo, hi = s * 30, (s + 1) * 30
        if hi * 1440 > len(all_rows):
            break
        end_i = len(all_rows) - lo * 1440
        start_i = len(all_rows) - hi * 1440
        chunk = all_rows[start_i:end_i]
        r = eng.run_v2(chunk, bias_fn(bias_kind, chunk), equity0=EQ, **params)
        segs.append(round(r["pnl"], 1))
        if r["pnl"] > 0:
            goods += 1
    return {"green_segs": f"{goods}/{len(segs)}", "seg_pnls": segs}


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    rows_map = {f"{d}d": all_rows[-(d * 1440) :] for d in WINDOWS}
    print(f"finalize ETH bars={len(all_rows)}", flush=True)

    # Same grid / step as search_eth_stable_freq.py
    softs = [None, 3.5, 4.0, 4.5, 5.0, 6.0]
    tps = [5, 6, 8]
    adds = [8, 10, 12]
    sls = [15, 18, 20, 25]
    max_adds_l = [0, 1, 2, 3]
    holds = [90, 120, 150, 180]
    cools = [1, 2, 3, 5]
    m1s = ["either", "ema"]
    biases = ["none", "15m", "1h", "15m_chop"]

    cfgs = []
    for soft, tp, add, sl, max_adds, hold, cool, m1, bk in itertools.product(
        softs, tps, adds, sls, max_adds_l, holds, cools, m1s, biases
    ):
        if soft is not None and soft >= tp:
            continue
        if sl < tp * 2:
            continue
        if bk == "none" and max_adds >= 3 and cool <= 1 and soft is not None and soft <= 4.0:
            continue
        cfgs.append(
            dict(
                soft_tp=soft,
                tp_pts=float(tp),
                add_pts=float(add),
                sl_pts=float(sl),
                max_adds=max_adds,
                max_hold=hold,
                cool=cool,
                m1=m1,
                fee=0.0002,
                bias=bk,
            )
        )
    step = max(1, len(cfgs) // 1200)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} step={step}", flush=True)

    # Precompute biases once per window
    bias_cache = {bk: {wk: bias_fn(bk, rows_map[wk]) for wk in rows_map} for bk in biases}

    tiers = {8: [], 5: [], 3: []}
    long_green = []

    for i, raw in enumerate(cfgs, 1):
        kw = {k: v for k, v in raw.items() if k != "bias"}
        bk = raw["bias"]
        w30 = eng.run_v2(rows_map["30d"], bias_cache[bk]["30d"], equity0=EQ, **kw)
        if w30["pnl"] <= 0:
            if i % 200 == 0:
                print(f"... {i}/{len(cfgs)} t8={len(tiers[8])}", flush=True)
            continue
        outs = {
            wk: eng.run_v2(rows_map[wk], bias_cache[bk][wk], equity0=EQ, **kw) for wk in rows_map
        }
        green_long = all(outs[f"{d}d"]["pnl"] > 0 for d in (60, 180, 365))
        green_all = all(outs[f"{d}d"]["pnl"] > 0 for d in WINDOWS)
        if not green_long:
            continue
        row = {
            "bias": bk,
            "params": kw,
            "windows": {
                k: {kk: outs[k][kk] for kk in ("n", "per_day", "win", "pnl", "dd")} for k in outs
            },
            "green_long": True,
            "green_all": green_all,
            "score": outs["365d"]["pnl"] + 0.3 * outs["180d"]["pnl"] + 0.2 * outs["60d"]["pnl"],
        }
        long_green.append(row)
        pd = outs["30d"]["per_day"]
        for thr in (8, 5, 3):
            if pd >= thr and all(outs[f"{d}d"]["per_day"] >= thr * 0.5 for d in (60, 180, 365)):
                tiers[thr].append(row)
                print(
                    f"HIT ge{thr} bias={bk} score={row['score']:.1f} "
                    f"30d={outs['30d']['pnl']:.1f}/{pd:.1f}pd "
                    f"365d={outs['365d']['pnl']:.1f}/{outs['365d']['per_day']:.1f}pd "
                    f"params={kw}",
                    flush=True,
                )
        if i % 200 == 0:
            print(f"... {i}/{len(cfgs)} long={len(long_green)} t8={len(tiers[8])}", flush=True)

    for thr in tiers:
        tiers[thr].sort(key=lambda x: x["score"], reverse=True)
    long_green.sort(key=lambda x: x["score"], reverse=True)

    picks = {}
    for thr in (8, 5, 3):
        if tiers[thr]:
            top = dict(tiers[thr][0])
            top["segments"] = segment_stats(all_rows, top["params"], top["bias"])
            picks[f"ge{thr}pd"] = top

    best_long = None
    if long_green:
        best_long = dict(long_green[0])
        best_long["segments"] = segment_stats(all_rows, best_long["params"], best_long["bias"])

    if picks.get("ge8pd"):
        verdict, pick = "found_ge8", picks["ge8pd"]
    elif picks.get("ge5pd"):
        verdict, pick = "found_ge5", picks["ge5pd"]
    elif picks.get("ge3pd"):
        verdict, pick = "found_ge3", picks["ge3pd"]
    elif best_long:
        verdict, pick = "only_low_freq_long_green", best_long
    else:
        verdict, pick = "none_long_green", None

    report = {
        "equity0": EQ,
        "fee": 0.0002,
        "ctVal": eng.CT,
        "cache_days": round(len(all_rows) / 1440, 1),
        "n_cfgs": len(cfgs),
        "n_green_long_any_freq": len(long_green),
        "tiers": {str(k): len(v) for k, v in tiers.items()},
        "picks": picks,
        "best_long_green_any": best_long,
        "top_tier8": tiers[8][:5],
        "top_tier5": tiers[5][:5],
        "top_tier3": tiers[3][:5],
        "xau_box_dense_500u": {
            "note": "XAU 1H box-dense @500U/20x — mid-freq but multi-window green",
            "per_day": 1.38,
            "windows": {
                "14d": {"ret_pct": 1.96, "dd": 4.12, "trades": 11},
                "30d": {"ret_pct": 6.12, "dd": 20.11, "trades": 41},
                "60d": {"ret_pct": 22.3, "dd": 24.69, "trades": 90},
                "180d": {"ret_pct": 56.0, "dd": 20.05, "trades": 210},
                "365d": {"ret_pct": 222.88, "dd": 13.24, "trades": 502},
            },
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    rec = {
        "name": "eth_stable_freq_search",
        "inst_id": "ETH-USDT-SWAP",
        "equity0": EQ,
        "live": False,
        "question": "高频开仓且多窗口稳定盈利（不限周末）？",
        "verdict": verdict,
        "pick": pick,
        "compare": {
            "eth_soft_avg_no_filter_20pd": {
                "note": "近60~180天强，满年崩（365d约-1700U）",
                "per_day": 22,
            },
            "xau_box_dense": {
                "note": "14→365全绿，约1.4单/天，365d约+223%@500U",
                "per_day": 1.38,
                "365d_ret_pct": 222.88,
            },
            "xau_london_orb": {
                "note": "满年最稳之一，但仅~0.7单/天",
                "per_day": 0.73,
                "365d_pnl": 425.2,
            },
        },
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== RESULT ===", flush=True)
    print("verdict", verdict, "tiers", report["tiers"], flush=True)
    if pick:
        print("bias", pick.get("bias"), "params", pick.get("params"), flush=True)
        for k, v in (pick.get("windows") or {}).items():
            print(f"  {k}: {v}", flush=True)
        print("segments", pick.get("segments"), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
