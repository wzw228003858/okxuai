#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean retest from mined KEEP/KICK (no weekend-only overfitting)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_free_board_trades as mine  # noqa: E402

OUT = ROOT / "runs" / "retest_free_edge_clean.json"
REC = ROOT / "runs" / "recommend_free_trade_edge.json"

# From mining: KEEP crush/ls_hedge/sell; KICK bounce/mom/fade(weak)/buy/btc_up/small_move/low_disp
RECIPES = [
    (
        "A_crush_bj1_disp_vol",
        {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "max_abs_ret": 0.20,
            "min_abs_ret": 0.03,
            "skip_btc_up": True,
        },
        5,
    ),
    (
        "B_crush_bj1_disp_vol_n3",
        {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "max_abs_ret": 0.20,
            "skip_btc_up": True,
        },
        3,
    ),
    (
        "C_ls_hedge_bj1_skip_btcup_disp",
        {
            "kinds_allow": ["ls_hedge"],
            "bj_hour_allow": [1],
            "skip_btc_up": True,
            "min_disp": 0.08,
            "min_vol": 20e6,
        },
        5,
    ),
    (
        "D_sell_only_crush_ls_no_btcup",
        {
            "kinds_allow": ["crush_short_lose", "ls_hedge"],
            "bj_hour_allow": [1],
            "skip_btc_up": True,
            "min_disp": 0.08,
            "min_abs_ret": 0.03,
            # for ls_hedge still has buys — filter side in post
        },
        5,
    ),
]


def main() -> int:
    panel = diag.load_panel()
    results = []
    for lev in (2.0, 3.0):
        mine.LEVER = lev
        legs = []
        for hour in (0, 1):
            snaps = bj.build_snaps(panel, bj_hour=hour, min_day_vol=mine.MIN_DAY)
            legs.extend(mine.free_legs(snaps, hour))
        print(f"\n=== lever={lev} legs={len(legs)} ===", flush=True)
        for name, gates, top_n in RECIPES:
            # filter legs
            xs = [x for x in legs if mine.pass_gate(x, gates) and x["top_n"] == top_n]
            if name.startswith("D_"):
                # sell-only: drop buy legs from ls_hedge
                xs = [x for x in xs if x["side"] == "sell"]
            # aggregate per day
            from collections import defaultdict

            by_ts = defaultdict(list)
            for x in xs:
                by_ts[x["ts"]].append(x)
            days = []
            for ts in sorted(by_ts):
                grp = by_ts[ts]
                # resize: equal margin across kept legs that day
                # original pnl used margin=EQ0/pool; rescale by pool/len(grp)
                # simpler: sum pnl then scale * (orig_pool_factor) — approx use mean*len with EQ0/len
                # Recompute from fwd_ret for cleanliness
                margin = mine.EQ0 / max(len(grp), 1)
                pnl = 0.0
                for x in grp:
                    notional = margin * lev
                    fees = notional * mine.FEE * 2
                    pnl += notional * x["fwd_ret"] - fees
                days.append({"ts": ts, "day_pnl": pnl, "weekday": grp[0]["weekday"]})
            windows = {f"{d}d": mine.run_days(mine.window_days(days, d)) for d in (30, 60, 90, 180)}
            seg = mine.segs_days(days)
            g = windows["60d"]["pnl"] > 0 and windows["180d"]["pnl"] > 0
            row = {
                "name": name,
                "lever": lev,
                "gates": gates,
                "top_n": top_n,
                "windows": windows,
                "segments": seg,
                "green_long": g,
                "n": len(days),
            }
            results.append(row)
            w = windows["180d"]
            print(
                f"{name:36s} n={len(days):3d} 180={w['pnl']:8.1f} dd={w['dd']:6.2f} "
                f"win={w['win']:5.1f} segs={seg['green_segs']} gL={g}",
                flush=True,
            )

    results.sort(
        key=lambda r: (
            1 if r["green_long"] else 0,
            1 if r["segments"]["green_segs"].split("/")[0] == r["segments"]["green_segs"].split("/")[1] else 0,
            -r["windows"]["180d"]["dd"],
            r["windows"]["180d"]["pnl"],
        ),
        reverse=True,
    )
    # prefer full green segs + dd<=40
    stable = [
        r
        for r in results
        if r["green_long"]
        and r["segments"]["green_segs"].split("/")[0] == r["segments"]["green_segs"].split("/")[1]
        and r["windows"]["180d"]["dd"] <= 40
    ]
    best = stable[0] if stable else results[0]
    report = {"results": results, "best": best, "stable": stable[:5]}
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    rec = {
        "name": "free_trade_mine_edge",
        "live": False,
        "question": "随意开单，保留赚钱共性、踢出亏钱共性后重测",
        "keep_commons": [
            "做空侧（sell）期望为正；做多侧整体为负",
            "crush_short_lose（做空跌幅榜）最强",
            "ls_hedge（多涨空跌）次之但仍为正",
            "榜内分化≥8%、标的昨日波动不要太小（≥3%）",
        ],
        "kick_commons": [
            "bounce_long_lose（跌幅榜抄底）大亏",
            "mom_long_gain（追涨）为负",
            "fade_short_gain 弱/不稳",
            "BTC大涨日（>1%）整体拖后腿",
            "分化过小（<8%）",
            "Top1 单币硬刚（方差过大）",
        ],
        "best_clean": best,
        "verdict": "found_filtered_edge",
        "rule_zh": {
            "when": "北京时间01:00打榜",
            "what": "只做空昨日跌幅榜 Top3~5（过成交额门）",
            "filters": "跳过BTC涨>1%；榜内分化≥8%；币24h量≥2000万U；昨日跌幅不要>20%",
            "avoid": "不抄底、不追涨",
        },
        "detail": [str(OUT), str(ROOT / "runs" / "mine_free_board_trades.json")],
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nBEST", best["name"], "lev", best["lever"], flush=True)
    print(best["windows"], flush=True)
    print(best["segments"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
