#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Find stable profitable add/soft strategy (no daily-trade quota).

Target: 14+30+60+180+365 all green @500U Maker; allow 补仓.
Primary: ETH; also probe XAU with scaled pts.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

OUT = ROOT / "runs" / "backtest_stable_add.json"
REC = ROOT / "runs" / "recommend_stable_add.json"
EQ = 500.0


def windows(rows):
    out = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 365) if len(rows) >= d * 1440}
    out["all"] = rows
    return out


def bias_fn(kind, rows):
    if kind == "none":
        return cmp.bias_none(rows)
    if kind == "1h":
        return cmp.bias_ema_regime(rows, 60)
    if kind == "15m":
        return cmp.bias_ema_regime(rows, 15)
    if kind == "15m_chop":
        return cmp.bias_ema_regime_skip_chop(rows, 15, adx_min=20, mode="flat")
    if kind == "1h_chop":
        return cmp.bias_ema_regime_skip_chop(rows, 60, adx_min=18, mode="flat")
    if kind == "dual":
        return cmp.bias_dual_ema_align(rows)
    if kind == "4h":
        return cmp.bias_ema_regime(rows, 240)
    raise KeyError(kind)


def eval_all(rows_map, kind, **kw):
    out = {}
    for name, rows in rows_map.items():
        out[name] = eng.run_v2(rows, bias_fn(kind, rows), equity0=EQ, **kw)
    return out


def all_green(outs, keys=("14d", "30d", "60d", "180d", "365d")):
    return all(outs.get(k, {}).get("pnl", -1) > 0 for k in keys)


def search_asset(inst_tag, cache, ct, scale=1.0):
    eng.CT = ct
    rows = json.loads(cache.read_text(encoding="utf-8"))
    print(f"\n===== {inst_tag} bars={len(rows)} days≈{len(rows)/1440:.1f} ct={ct} =====", flush=True)
    rows_map = windows(rows)

    # point grids (ETH-native * scale for XAU)
    soft_tps = [None if s is None else s * scale for s in (3.0, 3.5, 4.0, 4.5, 5.0, 6.0, None)]
    tps = [t * scale for t in (5.0, 6.0, 8.0)]
    adds = [a * scale for a in (8.0, 10.0, 12.0, 15.0, 20.0)]
    sls = [s * scale for s in (20.0, 25.0, 30.0, 40.0, 50.0)]

    cfgs = []
    for bias in ("1h", "1h_chop", "15m_chop", "dual", "4h", "none"):
        for soft in soft_tps:
            for tp in tps:
                if soft is not None and soft >= tp:
                    continue
                for add in adds:
                    for sl in sls:
                        if sl < tp * 2.5:
                            continue
                        for max_adds in (1, 2, 3):
                            for hold, cool in ((120, 2), (150, 2), (180, 3), (240, 5)):
                                for risk, mcap in ((0.005, 0.08), (0.008, 0.12), (0.012, 0.15)):
                                    for m1 in ("ema", "either"):
                                        cfgs.append(
                                            dict(
                                                bias=bias,
                                                soft_tp=soft,
                                                tp_pts=tp,
                                                add_pts=add,
                                                sl_pts=sl,
                                                max_adds=max_adds,
                                                max_hold=hold,
                                                cool=cool,
                                                risk_frac=risk,
                                                margin_cap_frac=mcap,
                                                m1=m1,
                                                fee=0.0002,
                                            )
                                        )

    # subsample
    step = max(1, len(cfgs) // 1200)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} step={step}", flush=True)

    hits365, hits180, dual = [], [], []
    for i, raw in enumerate(cfgs, 1):
        kw = {k: v for k, v in raw.items() if k != "bias"}
        bias = raw["bias"]
        # screen 30d
        try:
            w30 = eng.run_v2(rows_map["30d"], bias_fn(bias, rows_map["30d"]), equity0=EQ, **kw)
        except Exception:
            continue
        if w30["pnl"] <= 0 or w30["dd"] > 25:
            if i % 150 == 0:
                print(f"... {i}/{len(cfgs)} h365={len(hits365)} h180={len(hits180)}", flush=True)
            continue
        try:
            outs = eval_all(rows_map, bias, **kw)
        except Exception:
            continue
        name = (
            f"{bias}|soft{raw['soft_tp']}_tp{raw['tp_pts']}_add{raw['add_pts']}_sl{raw['sl_pts']}"
            f"_a{raw['max_adds']}_h{raw['max_hold']}_r{raw['risk_frac']}_{raw['m1']}"
        )
        row = {"name": name, "params": raw, "windows": outs, "asset": inst_tag}
        row["g180"] = all_green(outs, ("14d", "30d", "60d", "180d"))
        row["g365"] = all_green(outs, ("14d", "30d", "60d", "180d", "365d"))
        row["score"] = round(
            outs["30d"]["pnl"]
            + 0.5 * outs["14d"]["pnl"]
            + 0.4 * outs["60d"]["pnl"]
            + 0.3 * outs.get("180d", {}).get("pnl", 0)
            + (0.5 * outs["365d"]["pnl"] if outs.get("365d", {}).get("pnl", 0) > 0 else 0.1 * outs.get("365d", {}).get("pnl", 0))
            - outs["365d"]["dd"] * 0.5,
            2,
        )
        if outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0:
            dual.append(row)
        if row["g180"]:
            hits180.append(row)
        if row["g365"]:
            hits365.append(row)
        if i % 150 == 0:
            print(f"... {i}/{len(cfgs)} h365={len(hits365)} h180={len(hits180)} dual={len(dual)}", flush=True)

    hits365.sort(key=lambda x: (x["windows"]["365d"]["pnl"], -x["windows"]["365d"]["dd"]), reverse=True)
    hits180.sort(key=lambda x: (x["windows"].get("365d", {}).get("pnl", -9999), x["windows"]["180d"]["pnl"]), reverse=True)
    dual.sort(key=lambda x: x["score"], reverse=True)

    def show(title, lst, n=15):
        print(f"\n=== {inst_tag} {title} ({len(lst)}) ===", flush=True)
        for r in lst[:n]:
            w = r["windows"]
            p180 = w.get("180d", {}).get("pnl", float("nan"))
            p365 = w.get("365d", {}).get("pnl", float("nan"))
            d365 = w.get("365d", {}).get("dd", float("nan"))
            print(
                f"14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} 60={w['60d']['pnl']:7.1f} "
                f"180={p180:7.1f} 365={p365:7.1f} dd365={d365:5.1f} "
                f"/d30={w['30d']['per_day']:4.1f}  {r['name']}",
                flush=True,
            )

    show("365 GREEN", hits365)
    show("180 GREEN (best by 365)", hits180)
    show("TOP score dual", dual)
    return {
        "asset": inst_tag,
        "cache_days": round(len(rows) / 1440, 1),
        "n_g365": len(hits365),
        "n_g180": len(hits180),
        "green365": hits365[:25],
        "green180": hits180[:25],
        "dual_top": dual[:25],
        "best": hits365[0] if hits365 else (hits180[0] if hits180 else None),
    }


def main() -> int:
    report = {"equity0": EQ, "fee": 0.0002, "assets": {}}
    eth = search_asset(
        "ETH",
        ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json",
        ct=0.1,
        scale=1.0,
    )
    report["assets"]["ETH"] = eth

    xau = search_asset(
        "XAU",
        ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json",
        ct=0.001,
        scale=3.0,  # ~soft9..18 / tp15..24 style
    )
    report["assets"]["XAU"] = xau

    # pick global best: prefer g365
    cands = []
    for a in (eth, xau):
        if a.get("best"):
            cands.append(a["best"])
    cands.sort(
        key=lambda r: (
            r.get("g365", False),
            r.get("g180", False),
            r["windows"].get("365d", {}).get("pnl", -9999),
        ),
        reverse=True,
    )
    best = cands[0] if cands else None
    report["recommend"] = best
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best and best.get("g365"):
        REC.write_text(
            json.dumps(
                {
                    "name": "stable_add_500",
                    "live": False,
                    "equity0": EQ,
                    "asset": best["asset"],
                    "inst_id": "ETH-USDT-SWAP" if best["asset"] == "ETH" else "XAU-USDT-SWAP",
                    "params": best["params"],
                    "backtest": best["windows"],
                    "allows_adds": True,
                    "no_daily_quota": True,
                    "note": "Year-stable soft/add search; Maker fee assumed.",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("RECOMMEND", best["asset"], best["name"], flush=True)
    else:
        REC.write_text(
            json.dumps(
                {
                    "name": "stable_add_500",
                    "live": False,
                    "found_365_green": False,
                    "best_effort": best,
                    "conclusion": "未找到14+30+60+180+365全绿的补仓策略；见 backtest_stable_add.json 的180绿/近优。",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("NO full-year green add strategy", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
