#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU 500U search: target ~10+/day and multi-window profit."""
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
OUT = ROOT / "runs" / "backtest_xau_profit_500.json"
REC = ROOT / "runs" / "recommend_xau_avg.json"

eng.CT = 0.001
EQUITY0 = 500.0


def eval_cfg(rows_map, both_map, **kw):
    out = {}
    for name, rows in rows_map.items():
        w = eng.run_v2(rows, both_map[name], equity0=EQUITY0, **kw)
        out[name] = {
            **w,
            "ret_pct": round(w["pnl"] / EQUITY0 * 100, 2),
            "equity1": round(EQUITY0 + w["pnl"], 2),
        }
    return out


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    rows_map = {
        "14d": all_rows[-(14 * 1440) :],
        "30d": all_rows[-(30 * 1440) :],
        "60d": all_rows[-(60 * 1440) :],
    }
    both_map = {k: cmp.bias_none(v) for k, v in rows_map.items()}
    print(
        f"XAU equity={EQUITY0} ctVal={eng.CT} px={all_rows[-1][4]}",
        flush=True,
    )

    # grid around known green island + neighbors
    cfgs = []
    for soft in (8, 10, 12, 14, 15, None):
        for tp in (12, 15, 18, 20, 22):
            if soft is not None and soft >= tp:
                continue
            for add in (10, 12, 15, 18, 20):
                for sl in (30, 40, 50, 60):
                    if sl < tp * 1.5:
                        continue
                    for hold in (150, 180, 210):
                        for cool in (1, 2):
                            for m1 in ("either", "ema"):
                                cfgs.append(
                                    dict(
                                        soft_tp=None if soft is None else float(soft),
                                        tp_pts=float(tp),
                                        add_pts=float(add),
                                        sl_pts=float(sl),
                                        max_hold=hold,
                                        cool=cool,
                                        m1=m1,
                                        fee=0.0002,
                                        max_adds=3,
                                    )
                                )

    # subsample if too many
    step = max(1, len(cfgs) // 1200)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} (step={step})", flush=True)

    scored = []
    for i, kw in enumerate(cfgs, 1):
        # fast screen on 30d first
        w30 = eng.run_v2(
            rows_map["30d"],
            both_map["30d"],
            equity0=EQUITY0,
            **kw,
        )
        if w30["pnl"] <= 0 or w30["per_day"] < 8:
            if i % 100 == 0:
                print(f"... {i}/{len(cfgs)} kept={len(scored)}", flush=True)
            continue
        # full windows
        res = eval_cfg(rows_map, both_map, **kw)
        # prefer 14+30 green; bonus if 60 green
        score = res["30d"]["pnl"] + 0.5 * res["14d"]["pnl"]
        if res["14d"]["pnl"] <= 0:
            score -= 50
        if res["60d"]["pnl"] > 0:
            score += 0.3 * res["60d"]["pnl"]
        else:
            score += 0.1 * res["60d"]["pnl"]  # soft penalty
        scored.append({"kw": kw, "windows": res, "score": round(score, 2)})
        if i % 100 == 0:
            print(f"... {i}/{len(cfgs)} kept={len(scored)}", flush=True)

    scored.sort(key=lambda x: x["score"], reverse=True)
    print(f"\nkept={len(scored)}", flush=True)
    print("=== TOP ===", flush=True)
    for s in scored[:15]:
        w = s["windows"]
        kw = s["kw"]
        print(
            f"score={s['score']:7.1f} | "
            f"14d={w['14d']['pnl']:7.1f}(/d{w['14d']['per_day']:.1f}) "
            f"30d={w['30d']['pnl']:7.1f}(/d{w['30d']['per_day']:.1f}) "
            f"60d={w['60d']['pnl']:7.1f}(/d{w['60d']['per_day']:.1f}) | "
            f"soft={kw['soft_tp']} tp={kw['tp_pts']} add={kw['add_pts']} "
            f"sl={kw['sl_pts']} h={kw['max_hold']} c={kw['cool']} {kw['m1']}",
            flush=True,
        )

    best = scored[0] if scored else None
    # also list dual-green 14&30
    dual = [
        s
        for s in scored
        if s["windows"]["14d"]["pnl"] > 0 and s["windows"]["30d"]["pnl"] > 0
    ]
    triple = [s for s in dual if s["windows"]["60d"]["pnl"] > 0]
    print(f"dual14+30 green: {len(dual)}  triple60 green: {len(triple)}", flush=True)

    report = {
        "inst": "XAU-USDT-SWAP",
        "equity0": EQUITY0,
        "ctVal": eng.CT,
        "fee_assume": 0.0002,
        "target": "日均约10单可接受；优先多窗口盈利",
        "top": scored[:20],
        "dual_green": dual[:10],
        "triple_green": triple[:10],
        "best": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        kw = best["kw"]
        w = best["windows"]
        rec = {
            "name": "xau_avg_soft_maker_500",
            "inst_id": "XAU-USDT-SWAP",
            "equity0": EQUITY0,
            "live": False,
            "params": {
                "add_pts": kw["add_pts"],
                "tp_pts": kw["tp_pts"],
                "sl_pts": kw["sl_pts"],
                "max_adds": 3,
                "soft_tp": kw["soft_tp"],
                "max_hold": kw["max_hold"],
                "cool": kw["cool"],
                "m1": kw["m1"],
                "fee_assume": 0.0002,
                "ctVal": 0.001,
                "lever": 10,
            },
            "rules": {
                "entry": "1m EMA/动量 either；无高周期过滤",
                "tp": "层止盈 + soft 提前止盈",
                "sl": "满4份均价止损",
                "add": "等额补仓最多3次",
                "fee_note": "Maker 万2；taker 勿用",
            },
            "backtest": {
                "14d": w["14d"],
                "30d": w["30d"],
                "60d": w["60d"],
            },
        }
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", REC, flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
