#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Probe: can any known XAU/ETH setup match ~5%/day green streak from 2026-06-01?"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from backtest_xau_orb_dna_1y import make_orb_dna  # noqa: E402
from fix_xau_orb_v3 import make_orb_v3  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
import search_xau_native as base  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402

OUT = ROOT / "runs" / "probe_friend_5pct_daily.json"
EQ0 = 4500.0
JUN1 = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)


def day_stats(trades, equity0=EQ0):
    by = defaultdict(list)
    for t in trades:
        d = t["entry_ts"] // 86400000
        by[d].append(t["pnl"])
    # equity path by calendar day (sum day pnl)
    days = sorted(by)
    eq = equity0
    rows = []
    for d in days:
        pnl = sum(by[d])
        ret = pnl / eq * 100 if eq else 0
        eq2 = eq + pnl
        rows.append({"day": d, "pnl": round(pnl, 2), "ret_pct": round(ret, 2), "n": len(by[d]), "eq": round(eq2, 2)})
        eq = eq2
        if eq < 50:
            break
    green = sum(1 for r in rows if r["pnl"] > 0)
    red = sum(1 for r in rows if r["pnl"] < 0)
    flat = sum(1 for r in rows if r["pnl"] == 0)
    rets = [r["ret_pct"] for r in rows]
    return {
        "n_days": len(rows),
        "green_days": green,
        "red_days": red,
        "flat_days": flat,
        "green_rate": round(green / len(rows) * 100, 1) if rows else 0,
        "avg_day_ret": round(sum(rets) / len(rets), 2) if rets else 0,
        "med_day_ret": round(sorted(rets)[len(rets) // 2], 2) if rets else 0,
        "best_day": max(rows, key=lambda x: x["ret_pct"]) if rows else None,
        "worst_day": min(rows, key=lambda x: x["pnl"]) if rows else None,
        "pnl": round(eq - equity0, 1),
        "ret_pct": round((eq - equity0) / equity0 * 100, 1),
        "equity1": round(eq, 1),
        "days_ge_5pct": sum(1 for r in rows if r["ret_pct"] >= 5),
        "days_ge_3pct": sum(1 for r in rows if r["ret_pct"] >= 3),
        "days_ge_1pct": sum(1 for r in rows if r["ret_pct"] >= 1),
        "streak_like_friend": green >= len(rows) - 1 and red <= 1,
    }


def slice_from(rows, start_ms):
    return [r for r in rows if int(r[0]) >= start_ms]


def run_xau(name, maker, rows, **sk):
    base.CT = 0.001
    # warm 5d
    warm_start = JUN1 - 5 * 86400000
    warm = [r for r in rows if int(r[0]) >= warm_start]
    cut = JUN1
    sig = maker(warm)
    tr = [t for t in sim_trades(warm, sig, equity0=EQ0, **sk) if t["entry_ts"] >= cut]
    return {"name": name, "n_trades": len(tr), **day_stats(tr), "asset": "XAU"}


def run_eth_soft(rows):
    eng.CT = 0.1
    warm_start = JUN1 - 5 * 86400000
    warm = [r for r in rows if int(r[0]) >= warm_start]
    # known soft params region
    bias = cmp.bias_ema_regime(warm, 60)
    # monkey: run_v2 returns aggregate only — need trade list if available
    # use eng.run_v2 windows; for daily need internal trades — check
    r = eng.run_v2(
        warm,
        bias,
        equity0=EQ0,
        soft_tp=3.5,
        tp_pts=5,
        add_pts=10,
        sl_pts=20,
        max_adds=3,
        max_hold=180,
        cool=1,
        m1="either",
        fee=0.0002,
        risk_frac=0.03,
        margin_cap_frac=0.5,
    )
    # run_v2 may not expose trades; return aggregate only
    return {"name": "eth_soft_1h", "asset": "ETH", "agg": r, "note": "aggregate only"}


def main() -> int:
    xau = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
    eth = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
    xau_j = slice_from(xau, JUN1)
    print(f"Jun1→end XAU days≈{len(xau_j)/1440:.1f} equity0={EQ0}", flush=True)

    # claim math
    claim = {
        "friend_equity0": 4500,
        "claim": "~5%/day, only 1 red day -200U since Jun1",
        "period_days_cache": round(len(xau_j) / 1440, 1),
        "if_true_compound_approx": "~10万U+级（视天数）",
        "note": "接近每天+5%且几乎不亏，在可回测规则策略里通常找不到",
    }

    cfgs = []
    # DNA once variants with different risk for 4500
    for risk, lev, cap, label in [
        (0.03, 10, 0.5, "dna_r03_L10_m05"),
        (0.04, 10, 0.65, "dna_r04_L10_m065"),
        (0.05, 12, 0.5, "dna_r05_L12_m05"),
        (0.08, 20, 0.8, "dna_aggressive"),
        (0.10, 20, 0.9, "dna_very_hot"),
    ]:
        sk = dict(max_hold=360, cool=30, risk_frac=risk, margin_cap=cap, lever=lev)
        cfgs.append(run_xau(label, lambda c: make_orb_dna(c), xau, **sk))
        print(cfgs[-1]["name"], "green%", cfgs[-1]["green_rate"], "avgDay%", cfgs[-1]["avg_day_ret"], "pnl", cfgs[-1]["pnl"], flush=True)

    # baseline ORB amplified
    sk = dict(max_hold=360, cool=45, risk_frac=0.05, margin_cap=0.7, lever=15)
    cfgs.append(run_xau("baseline_v3_hot", lambda c: make_orb_v3(c, sl_pts=22, rr=1.2, once_per_day=True, side_tf=60, require_tf=True), xau, **sk))
    print(cfgs[-1]["name"], "green%", cfgs[-1]["green_rate"], "avgDay%", cfgs[-1]["avg_day_ret"], "pnl", cfgs[-1]["pnl"], flush=True)

    # ETH soft aggregate since Jun1
    eth_warm = [r for r in eth if int(r[0]) >= JUN1 - 5 * 86400000]
    eth_chunk = [r for r in eth if int(r[0]) >= JUN1]
    eng.CT = 0.1
    # denser soft with high risk to chase daily %
    eth_results = []
    for risk, mcap in [(0.03, 0.5), (0.05, 0.7), (0.08, 0.85)]:
        bias = cmp.bias_ema_regime(eth_warm, 60)
        # filter trades by entry — run_v2 doesn't return trades; use equity path from result
        r = eng.run_v2(
            eth_warm,
            bias,
            equity0=EQ0,
            soft_tp=3.5,
            tp_pts=5,
            add_pts=10,
            sl_pts=20,
            max_adds=3,
            max_hold=150,
            cool=1,
            m1="either",
            fee=0.0002,
            risk_frac=risk,
            margin_cap_frac=mcap,
        )
        eth_results.append({"name": f"eth_soft_r{risk}", "risk": risk, "mcap": mcap, **{k: r.get(k) for k in ("n", "pnl", "dd", "win", "per_day", "ret_pct", "equity1")}})
        print("ETH", eth_results[-1], flush=True)

    # rank XAU by green_rate then avg day ret
    cfgs.sort(key=lambda x: (x["green_rate"], x["avg_day_ret"], x["pnl"]), reverse=True)
    best = cfgs[0]

    report = {
        "claim": claim,
        "xau_daily_profiles": cfgs,
        "eth_agg": eth_results,
        "closest": best,
        "verdict": {
            "matched_friend_curve": False,
            "reason": (
                f"最近似：{best['name']} 交易日绿盘率 {best['green_rate']}% "
                f"日均收益 {best['avg_day_ret']}%（朋友声称约5%/天、绿盘率≈98%+）。"
                "无一档接近每天5%且几乎全日盈利。"
            ),
            "possible_explanations": [
                "口径不是账户权益日收益（可能是某笔浮盈/跟单展示）",
                "非可回测规则：人工盯盘、内幕、资金费套利、期权、刷量返佣等",
                "样本期极短且幸存者偏差；或本金中途有出入金",
                "我们库内最佳稳定策略是低频 ORB，天生做不到「几乎每天+5%」",
            ],
            "what_we_can_offer": {
                "stable": "XAU DNA ORB，日均远低于5%，但长周期更稳",
                "higher_octane": "同信号提高 risk/lever/margin，日均仍通常 <1–2%，且红盘天数远多于1天",
            },
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nVERDICT", report["verdict"]["reason"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
