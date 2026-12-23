#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Search ETH high-freq configs that stay green across 30/60/180/365 @500U.

Constraint tiers: per_day >= 8 / 5 / 3. Maker fee. No live.
"""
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
WINDOWS = (30, 60, 180, 365)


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


def eval_cfg(rows_map, bias_kind: str, kw: dict) -> dict | None:
    outs = {}
    for d in WINDOWS:
        w = rows_map[f"{d}d"]
        r = eng.run_v2(w, bias_fn(bias_kind, w), equity0=EQ, **kw)
        outs[f"{d}d"] = r
    return outs


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"ETH stable-freq search bars={len(all_rows)} days≈{len(all_rows)/1440:.1f}", flush=True)
    rows_map = {f"{d}d": all_rows[-(d * 1440) :] for d in WINDOWS}
    rows_map["14d"] = all_rows[-(14 * 1440) :]

    # Dense but practical grid — prioritize surviving long windows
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
        # skip ultra-aggressive when no HTF bias (known year-killer)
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

    # subsample ~1200 for runtime
    step = max(1, len(cfgs) // 1200)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} (from denser grid step={step})", flush=True)

    tiers = {8: [], 5: [], 3: []}
    best_any = []  # green 60+180+365 regardless of freq
    screened = 0

    for i, raw in enumerate(cfgs, 1):
        kw = {k: v for k, v in raw.items() if k != "bias"}
        bk = raw["bias"]
        # cheap screen on 30d
        try:
            w30 = eng.run_v2(rows_map["30d"], bias_fn(bk, rows_map["30d"]), equity0=EQ, **kw)
        except Exception:
            continue
        if w30["pnl"] <= 0:
            if i % 150 == 0:
                print(f"... {i}/{len(cfgs)} screened={screened} t8={len(tiers[8])} t5={len(tiers[5])} t3={len(tiers[3])}", flush=True)
            continue
        screened += 1
        try:
            outs = eval_cfg(rows_map, bk, kw)
        except Exception:
            continue
        assert outs is not None
        # also 14d
        outs["14d"] = eng.run_v2(rows_map["14d"], bias_fn(bk, rows_map["14d"]), equity0=EQ, **kw)
        pd = outs["30d"]["per_day"]
        green_long = all(outs[f"{d}d"]["pnl"] > 0 for d in (60, 180, 365))
        green_all = all(outs[f"{d}d"]["pnl"] > 0 for d in (14, 30, 60, 180, 365))
        row = {
            "bias": bk,
            "params": kw,
            "windows": {k: {kk: outs[k][kk] for kk in ("n", "per_day", "win", "pnl", "dd")} for k in outs},
            "green_long": green_long,
            "green_all": green_all,
            "score": outs["365d"]["pnl"] + 0.3 * outs["180d"]["pnl"] + 0.2 * outs["60d"]["pnl"],
        }
        if green_long:
            best_any.append(row)
        for thr in (8, 5, 3):
            if green_long and pd >= thr:
                # require each long window also meets ~half freq (not a rare-trade fluke)
                if all(outs[f"{d}d"]["per_day"] >= thr * 0.5 for d in (60, 180, 365)):
                    tiers[thr].append(row)
        if i % 150 == 0:
            print(
                f"... {i}/{len(cfgs)} screened={screened} "
                f"t8={len(tiers[8])} t5={len(tiers[5])} t3={len(tiers[3])} long={len(best_any)}",
                flush=True,
            )

    for thr in tiers:
        tiers[thr].sort(key=lambda x: x["score"], reverse=True)
    best_any.sort(key=lambda x: x["score"], reverse=True)

    # rolling 30d segments for top candidates
    def segment_stats(params, bias_kind, n_seg=12):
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
            segs.append(r["pnl"])
            if r["pnl"] > 0:
                goods += 1
        return {"green_segs": f"{goods}/{len(segs)}", "seg_pnls": [round(x, 1) for x in segs]}

    picks = {}
    for thr in (8, 5, 3):
        if tiers[thr]:
            top = tiers[thr][0]
            picks[f"ge{thr}pd"] = {
                **top,
                "segments": segment_stats(top["params"], top["bias"]),
            }

    # if no high-freq long-green, still report best long-green and best 180d high-freq
    hf_short = []
    for raw in cfgs[:: max(1, len(cfgs) // 200)]:
        kw = {k: v for k, v in raw.items() if k != "bias"}
        bk = raw["bias"]
        try:
            o60 = eng.run_v2(rows_map["60d"], bias_fn(bk, rows_map["60d"]), equity0=EQ, **kw)
            o180 = eng.run_v2(rows_map["180d"], bias_fn(bk, rows_map["180d"]), equity0=EQ, **kw)
        except Exception:
            continue
        if o60["per_day"] >= 8 and o60["pnl"] > 0 and o180["pnl"] > 0:
            o365 = eng.run_v2(rows_map["365d"], bias_fn(bk, rows_map["365d"]), equity0=EQ, **kw)
            hf_short.append(
                {
                    "bias": bk,
                    "params": kw,
                    "60d": o60,
                    "180d": o180,
                    "365d": o365,
                    "score": o180["pnl"],
                }
            )
    hf_short.sort(key=lambda x: x["score"], reverse=True)

    report = {
        "equity0": EQ,
        "fee": 0.0002,
        "ctVal": eng.CT,
        "cache_days": round(len(all_rows) / 1440, 1),
        "n_cfgs": len(cfgs),
        "n_screened_30d_green": screened,
        "n_green_long_any_freq": len(best_any),
        "tiers": {str(k): len(v) for k, v in tiers.items()},
        "picks": picks,
        "best_long_green_any": (
            {
                **best_any[0],
                "segments": segment_stats(best_any[0]["params"], best_any[0]["bias"]),
            }
            if best_any
            else None
        ),
        "best_hf_60_180_green_top5": hf_short[:5],
        "top_tier3": tiers[3][:5],
        "top_tier5": tiers[5][:5],
        "top_tier8": tiers[8][:5],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # recommendation narrative
    if picks.get("ge8pd"):
        verdict = "found_ge8"
        pick = picks["ge8pd"]
    elif picks.get("ge5pd"):
        verdict = "found_ge5"
        pick = picks["ge5pd"]
    elif picks.get("ge3pd"):
        verdict = "found_ge3"
        pick = picks["ge3pd"]
    elif best_any:
        verdict = "only_low_freq_long_green"
        pick = report["best_long_green_any"]
    else:
        verdict = "none_long_green"
        pick = hf_short[0] if hf_short else None

    rec = {
        "name": "eth_stable_freq_search",
        "inst_id": "ETH-USDT-SWAP",
        "equity0": EQ,
        "live": False,
        "question": "高频开仓且多窗口稳定盈利（不限周末）？",
        "verdict": verdict,
        "pick": pick,
        "compare_xau_orb": {
            "note": "XAU伦敦ORB满年稳但低频~0.7单/天，见 recommend_xau_native.json",
            "365d_pnl": 425.2,
            "per_day": 0.73,
        },
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== RESULT ===", flush=True)
    print("verdict", verdict, flush=True)
    print("tiers", report["tiers"], "long_green", len(best_any), flush=True)
    if pick:
        print("pick bias", pick.get("bias"), "params", pick.get("params"), flush=True)
        w = pick.get("windows") or {}
        for k in ("14d", "30d", "60d", "180d", "365d"):
            if k in w:
                print(f"  {k}: {w[k]}", flush=True)
        if "segments" in pick:
            print("  segments", pick["segments"], flush=True)
    if hf_short:
        print("\nbest HF 60+180 green (365 may be red):", flush=True)
        h = hf_short[0]
        print(
            f"  bias={h['bias']} 60d={h['60d']['pnl']}/{h['60d']['per_day']}pd "
            f"180d={h['180d']['pnl']} 365d={h['365d']['pnl']} params={h['params']}",
            flush=True,
        )
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
