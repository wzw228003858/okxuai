#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨幅榜：整点→整点 24h 排名，扫 BJ H00–H23 开仓对比收益。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_gainer_hour_sweep as g  # noqa: E402
import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

EQ0 = 500.0
OUT = ROOT / "runs" / "bt_flows" / "gainer_hour_compare.json"
TXT = ROOT / "runs" / "bt_flows" / "gainer_hour_compare.txt"


def sim_block(legs, *, lever: float, sl: float | None):
    days = {x["day"] for x in legs}
    if not days:
        return None
    wins = g.windows(days)
    # patch lever/sl into simulate via temporary monkey
    orig_l, orig_sl = g.LEVER, g.SL

    def _sim(wlegs, n_win=1):
        # inline copy of g.simulate but with flex lever/sl
        from collections import defaultdict

        by_ts = defaultdict(list)
        for x in wlegs:
            by_ts[x["ts"]].append(x)
        eq = float(EQ0)
        peak = eq
        max_dd = 0.0
        min_eq = eq
        n_trade = n_sl = wins_n = 0
        blew = False
        for ts in sorted(by_ts):
            grp = by_ts[ts]
            if eq < 50 or not grp:
                continue
            budget = eq * g.FRAC / float(max(1, n_win))
            margin = budget / len(grp)
            pnl = 0.0
            for x in grp:
                ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], x["side"], sl)
                ret = max(-0.25, min(0.25, ret))
                notional = margin * lever
                pnl += notional * ret - notional * g.FEE * 2
                n_sl += int(reason == "sl")
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            dd = (peak - eq) / peak * 100 if peak else 0
            max_dd = max(max_dd, dd)
            wins_n += int(pnl > 0)
            n_trade += 1
            if eq <= 0:
                blew = True
                eq = 0.0
                break
        n_legs = len(wlegs)
        return {
            "end": round(eq, 2),
            "pnl": round(eq - EQ0, 2),
            "dd": round(max_dd, 1),
            "min": round(min_eq, 2),
            "trade": n_trade,
            "sl_rate": round(100 * n_sl / n_legs, 1) if n_legs else 0,
            "win": round(100 * wins_n / n_trade, 1) if n_trade else 0,
            "blew": blew,
            "n_legs": n_legs,
        }

    block = {w: _sim([x for x in legs if x["day"] in kd]) for w, kd in wins.items()}
    g.LEVER, g.SL = orig_l, orig_sl
    green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
    return {**block, "green": green}


def main() -> int:
    print("loading panel + snaps H00–H23…", flush=True)
    panel = d.load_panel()
    snap_cache = {}
    for h in range(24):
        snap_cache[h] = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        print(f"  H{h:02d} snaps={len(snap_cache[h])}", flush=True)

    # two fair setups: (A) 1x no SL  (B) live-like 5x SL10%
    setups = [
        ("1x_noSL", 1.0, None),
        ("5x_SL10", 5.0, 0.10),
    ]
    strategies = [
        ("fade", "sell"),
        ("mom", "buy"),
    ]

    results = {}
    lines = [
        "涨幅榜整点对比：排名=昨同整点→今同整点（24h），开仓=该整点 open，持有至次日同整点",
        f"门控 Top3→disp≥8% vol≥20M abs 3%~30% | 本金 {EQ0}U | equity×0.95",
        "fade=空涨幅榜 | mom=追涨做多",
        "",
    ]

    for setup_name, lever, sl in setups:
        for sname, side in strategies:
            key_prefix = f"{sname}|{setup_name}"
            print(f"\n=== {key_prefix} ===", flush=True)
            header = (
                f"{'H':>4} {'1m':>8} {'3m':>8} {'6m':>8} {'12m':>8} "
                f"{'dd%':>6} {'win':>5} {'sl%':>5} g blew"
            )
            print(header, flush=True)
            lines.append(f"=== {sname} @ {setup_name} (lever={lever}, sl={sl}) ===")
            lines.append(header)
            rows = []
            for h in range(24):
                # reuse legs_gainers which uses module TOP_N/GATES
                legs = g.legs_gainers(snap_cache[h], h, side=side)
                block = sim_block(legs, lever=lever, sl=sl)
                if not block:
                    continue
                b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
                row = {
                    "hour": h,
                    "1m": b1,
                    "3m": b3,
                    "6m": b6,
                    "12m": b12,
                    "green": block["green"],
                }
                rows.append(row)
                line = (
                    f"H{h:02d} {b1['end']:8.1f} {b3['end']:8.1f} {b6['end']:8.1f} {b12['end']:8.1f} "
                    f"{b12['dd']:6.1f} {b12['win']:5.1f} {b12['sl_rate']:5.1f} {block['green']} {b12['blew']}"
                )
                print(line, flush=True)
                lines.append(line)
            results[key_prefix] = rows

            # rank by green then 12m end then -dd
            ranked = sorted(
                rows,
                key=lambda r: (r["green"], r["12m"]["end"] > EQ0, -r["12m"]["dd"], r["12m"]["end"]),
                reverse=True,
            )
            lines.append("Top5:")
            for r in ranked[:5]:
                lines.append(
                    f"  H{r['hour']:02d} g={r['green']}/4 12m={r['12m']['end']:.1f} "
                    f"pnl={r['12m']['pnl']:+.1f} dd={r['12m']['dd']}% "
                    f"1m={r['1m']['end']:.1f} 3m={r['3m']['end']:.1f} 6m={r['6m']['end']:.1f}"
                )
            stable = [r for r in rows if r["green"] >= 4 and r["12m"]["end"] > EQ0 and not r["12m"]["blew"]]
            lines.append(
                "4/4 全绿小时: "
                + (", ".join(f"H{r['hour']:02d}" for r in stable) if stable else "无")
            )
            lines.append("")

    # cross summary: best hour per setup
    lines.append("=== 总览：各组合最佳整点（绿窗优先）===")
    for key, rows in results.items():
        if not rows:
            continue
        best = max(
            rows,
            key=lambda r: (r["green"], r["12m"]["end"] > EQ0, -r["12m"]["dd"], r["12m"]["end"]),
        )
        lines.append(
            f"{key:20s} best=H{best['hour']:02d} g={best['green']}/4 "
            f"12m={best['12m']['end']:.1f} dd={best['12m']['dd']}% "
            f"1m={best['1m']['end']:.1f} 3m={best['3m']['end']:.1f}"
        )

    # side-by-side 12m ends for fade 1x vs 5x
    lines.append("")
    lines.append("=== 空涨幅榜 12m 期末对照（H00–H23）===")
    lines.append(f"{'H':>4} {'1x_noSL':>10} {'5x_SL10':>10} {'1x_g':>4} {'5x_g':>4}")
    fade1 = {r["hour"]: r for r in results.get("fade|1x_noSL", [])}
    fade5 = {r["hour"]: r for r in results.get("fade|5x_SL10", [])}
    for h in range(24):
        a, b = fade1.get(h), fade5.get(h)
        if not a and not b:
            continue
        lines.append(
            f"H{h:02d} "
            f"{(a['12m']['end'] if a else float('nan')):10.1f} "
            f"{(b['12m']['end'] if b else float('nan')):10.1f} "
            f"{(a['green'] if a else 0):4d} {(b['green'] if b else 0):4d}"
        )

    lines.append("")
    lines.append("=== 追涨 12m 期末对照（H00–H23）===")
    lines.append(f"{'H':>4} {'1x_noSL':>10} {'5x_SL10':>10} {'1x_g':>4} {'5x_g':>4}")
    mom1 = {r["hour"]: r for r in results.get("mom|1x_noSL", [])}
    mom5 = {r["hour"]: r for r in results.get("mom|5x_SL10", [])}
    for h in range(24):
        a, b = mom1.get(h), mom5.get(h)
        if not a and not b:
            continue
        lines.append(
            f"H{h:02d} "
            f"{(a['12m']['end'] if a else float('nan')):10.1f} "
            f"{(b['12m']['end'] if b else float('nan')):10.1f} "
            f"{(a['green'] if a else 0):4d} {(b['green'] if b else 0):4d}"
        )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    OUT.write_text(json.dumps({"equity0": EQ0, "gates": g.GATES, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "\n".join(lines[-40:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
