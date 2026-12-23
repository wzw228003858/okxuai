#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Search XAU high-frequency + multi-window stable profit (~1y cache)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_freq.json"
REC = ROOT / "runs" / "recommend_xau_freq.json"

eng.CT = 0.001
EQ = 500.0
MIN_PD = 5.0  # trades/day floor for "frequent"


def win_map(all_rows):
    keys = [14, 30, 60, 90, 180, 365]
    out = {}
    for d in keys:
        n = d * 1440
        if len(all_rows) >= n:
            out[f"{d}d"] = all_rows[-n:]
    out["all"] = all_rows
    return out


def run(rows, bias, **kw):
    return eng.run_v2(rows, bias, equity0=EQ, **kw)


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"XAU freq search bars={len(all_rows)} days≈{len(all_rows)/1440:.1f}", flush=True)
    rows_map = win_map(all_rows)

    # bias variants (precompute per window)
    bias_kinds = {
        "none": lambda r: cmp.bias_none(r),
        "1h": lambda r: cmp.bias_ema_regime(r, 60),
        "15m_chop": lambda r: cmp.bias_ema_regime_skip_chop(r, 15, adx_min=18, mode="flat"),
    }

    cfgs = []
    # soft-avg family (fee-aware pts)
    for soft, tp in [(10, 14), (12, 15), (12, 18), (14, 18), (15, 20), (8, 12), (None, 15), (None, 18)]:
        for add in (10, 12, 15, 18):
            for sl in (35, 45, 55, 70):
                if sl < (tp or 15) * 1.8:
                    continue
                for max_adds in (0, 1, 2, 3):
                    for hold, cool in ((120, 1), (150, 1), (180, 2), (90, 1)):
                        for m1 in ("either", "ema"):
                            for bk in ("none", "1h", "15m_chop"):
                                cfgs.append(
                                    dict(
                                        soft_tp=None if soft is None else float(soft),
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

    # subsample dense grid
    step = max(1, len(cfgs) // 900)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} step={step}", flush=True)

    hits60, hits180, hits365, dual = [], [], [], []
    for i, raw in enumerate(cfgs, 1):
        kw = {k: v for k, v in raw.items() if k != "bias"}
        bk = raw["bias"]
        try:
            b30 = bias_kinds[bk](rows_map["30d"])
            w30 = run(rows_map["30d"], b30, **kw)
        except Exception:
            continue
        if w30["pnl"] <= 0 or w30["per_day"] < MIN_PD:
            if i % 100 == 0:
                print(f"... {i}/{len(cfgs)} h60={len(hits60)} h365={len(hits365)}", flush=True)
            continue
        try:
            outs = {}
            for name, rows in rows_map.items():
                outs[name] = run(rows, bias_kinds[bk](rows), **kw)
        except Exception:
            continue
        row = {"name": f"{bk}|soft{raw['soft_tp']}_tp{raw['tp_pts']}_add{raw['add_pts']}_sl{raw['sl_pts']}_a{raw['max_adds']}_h{raw['max_hold']}_c{raw['cool']}_{raw['m1']}", "params": raw, "windows": outs}
        row["all60"] = outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0 and outs["60d"]["pnl"] > 0
        row["all180"] = row["all60"] and outs.get("180d", {}).get("pnl", -1) > 0
        row["all365"] = row["all180"] and outs.get("365d", {}).get("pnl", -1) > 0
        row["pd30"] = outs["30d"]["per_day"]
        # score: frequency * stability
        score = outs["30d"]["pnl"] + 0.5 * outs["14d"]["pnl"]
        if row["all60"]:
            score += 0.4 * outs["60d"]["pnl"]
        if row["all180"]:
            score += 0.3 * outs["180d"]["pnl"]
        if row["all365"]:
            score += 0.3 * outs["365d"]["pnl"]
        score += min(outs["30d"]["per_day"], 15) * 2
        row["score"] = round(score, 2)

        if outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0:
            dual.append(row)
        if row["all60"]:
            hits60.append(row)
        if row["all180"]:
            hits180.append(row)
        if row["all365"]:
            hits365.append(row)
        if i % 100 == 0:
            print(f"... {i}/{len(cfgs)} h60={len(hits60)} h180={len(hits180)} h365={len(hits365)}", flush=True)

    def sort_key(r):
        return (r.get("all365"), r.get("all180"), r.get("all60"), r["score"], r["pd30"])

    for lst in (hits365, hits180, hits60, dual):
        lst.sort(key=sort_key, reverse=True)

    def show(title, rows, n=12):
        print(f"\n=== {title} ({len(rows)}) ===", flush=True)
        for r in rows[:n]:
            w = r["windows"]
            print(
                f"pd={r['pd30']:5.1f} 14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} "
                f"60={w['60d']['pnl']:7.1f} 180={w.get('180d',{}).get('pnl', float('nan')):7.1f} "
                f"365={w.get('365d',{}).get('pnl', float('nan')):7.1f}  {r['name']}",
                flush=True,
            )

    show("365 ALL GREEN + freq", hits365)
    show("180 ALL GREEN + freq", hits180)
    show("60 ALL GREEN + freq", hits60)
    show("14+30 dual (freq screen)", dual)

    best = hits365[0] if hits365 else (hits180[0] if hits180 else (hits60[0] if hits60 else None))
    # also best by year among dual with pd>=5 even if not all green — for honesty
    near = [r for r in dual if r["windows"].get("365d", {}).get("pnl", -999) > -50]
    near.sort(key=lambda r: (r["windows"].get("365d", {}).get("pnl", -999), r["pd30"]), reverse=True)

    report = {
        "equity0": EQ,
        "min_per_day": MIN_PD,
        "cache_days": round(len(all_rows) / 1440, 1),
        "n_green365": len(hits365),
        "n_green180": len(hits180),
        "n_green60": len(hits60),
        "green365": hits365[:20],
        "green180": hits180[:20],
        "green60": hits60[:20],
        "dual_top": dual[:20],
        "near_year": near[:15],
        "recommend": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_freq_stable_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "params": best["params"],
                    "backtest": best["windows"],
                    "per_day_30d": best["pd30"],
                    "note": "High-freq soft-avg / maker; multi-window green on ~1y cache",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("RECOMMEND", best["name"], "pd", best["pd30"], flush=True)
    else:
        # write honest negative + best compromise
        compromise = hits60[0] if hits60 else (dual[0] if dual else None)
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_freq_stable_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "found_freq_and_year_green": False,
                    "found_freq_and_60_green": bool(hits60),
                    "compromise": None
                    if not compromise
                    else {"params": compromise["params"], "backtest": compromise["windows"], "name": compromise["name"]},
                    "near_year": [
                        {"name": r["name"], "params": r["params"], "365d": r["windows"].get("365d"), "30d": r["windows"].get("30d")}
                        for r in near[:5]
                    ],
                    "conclusion": (
                        "在≥5单/天约束下，未找到14+30+60+180+365全绿；"
                        "高频易在中长周期回撤。低频ORB(1H)仍是满年稳健首选；"
                        "要高频放大优先ETH soft-avg。"
                    ),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("NO year-stable high-freq; wrote compromise if any", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
