#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨幅榜 @ BJ 11:00 — focused PnL report (fade short + mom long)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_gainer_hour_sweep as g  # noqa: E402
import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

HOUR = 11
EQ0 = 500.0
OUT = ROOT / "runs" / "bt_flows" / "gainer_h11.json"
TXT = ROOT / "runs" / "bt_flows" / "gainer_h11.txt"


def simulate_flex(legs, *, lever: float, sl: float | None, n_win: int = 1) -> dict:
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_trade = n_sl = wins = 0
    blew = False
    daily = []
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
        wins += int(pnl > 0)
        n_trade += 1
        daily.append({"day": grp[0]["day"], "pnl": round(pnl, 2), "eq": round(eq, 2)})
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    n_legs = len(legs)
    return {
        "end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret": round((eq - EQ0) / EQ0 * 100, 1),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 2),
        "trade": n_trade,
        "sl": n_sl,
        "sl_rate": round(100 * n_sl / n_legs, 1) if n_legs else 0,
        "win": round(100 * wins / n_trade, 1) if n_trade else 0,
        "blew": blew,
        "n_legs": n_legs,
        "daily": daily,
    }


def topn_filter(legs, top_n: int) -> list[dict]:
    """Keep only first top_n gainers per session (already gated)."""
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    out = []
    for ts in sorted(by_ts):
        grp = sorted(by_ts[ts], key=lambda z: -float(z["rank_ret"]))
        out.extend(grp[:top_n])
    return out


def main() -> int:
    print(f"loading panel + BJ H{HOUR:02d} snaps…", flush=True)
    panel = d.load_panel()
    snaps = bj.build_snaps(panel, bj_hour=HOUR, min_day_vol=d.MIN_DAY)
    print(f"  snaps={len(snaps)}", flush=True)

    # base gated Top3 candidates per side
    base = {
        "fade_short_gain": g.legs_gainers(snaps, HOUR, side="sell"),
        "mom_long_gain": g.legs_gainers(snaps, HOUR, side="buy"),
    }
    for k, v in base.items():
        print(f"  {k}: legs={len(v)} days={len({x['day'] for x in v})}", flush=True)

    configs = []
    for sname, legs0 in base.items():
        for top_n in (1, 2, 3):
            for lever in (1.0, 2.0, 5.0):
                for sl in (0.05, 0.10, None):
                    legs = topn_filter(legs0, top_n)
                    # fix side on legs (already set)
                    days = sorted({x["day"] for x in legs})
                    if not days:
                        continue
                    wins = g.windows(days)
                    block = {}
                    for wname, keepd in wins.items():
                        wlegs = [x for x in legs if x["day"] in keepd]
                        # temporarily need daily only on 12m
                        sim = simulate_flex(wlegs, lever=lever, sl=sl, n_win=1)
                        if wname != "12m":
                            sim = {k: v for k, v in sim.items() if k != "daily"}
                        block[wname] = sim
                    green = sum(
                        1
                        for w in ("1m", "3m", "6m", "12m")
                        if block[w]["end"] > EQ0 and not block[w]["blew"]
                    )
                    configs.append(
                        {
                            "strategy": sname,
                            "top_n": top_n,
                            "lever": lever,
                            "sl": sl,
                            "green": green,
                            **block,
                        }
                    )

    # sort: green, 12m alive+profit, -dd, 12m end
    def key(c):
        b12 = c["12m"]
        alive = 1 if (b12["end"] >= EQ0 * 0.9 and not b12["blew"]) else 0
        profit = 1 if b12["end"] > EQ0 else 0
        return (c["green"], alive, profit, -b12["dd"], b12["end"], c["3m"]["end"])

    configs.sort(key=key, reverse=True)

    lines = [
        f"涨幅榜 @ 北京时间 H{HOUR:02d}（每日 11:00 开仓，持有至次日同小时）",
        f"门控: TopN 涨幅 → disp≥8% vol≥20M abs 3%~30% | 本金 {EQ0}U | 仓位 equity×0.95",
        "fade_short_gain=空涨幅榜 | mom_long_gain=多涨幅榜（追涨）",
        "",
        f"{'strategy':18s} {'Tn':>2} {'Lv':>3} {'SL':>4} "
        f"{'1m':>9} {'3m':>9} {'6m':>9} {'12m':>9} {'dd%':>6} {'sl%':>5} {'win':>5} g blew",
    ]
    print("\n" + lines[0], flush=True)
    print(lines[-1], flush=True)

    for c in configs:
        sl_s = "—" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        b1, b3, b6, b12 = c["1m"], c["3m"], c["6m"], c["12m"]
        row = (
            f"{c['strategy']:18s} {c['top_n']:2d} {c['lever']:3.0f}x {sl_s:>4} "
            f"{b1['end']:9.1f} {b3['end']:9.1f} {b6['end']:9.1f} {b12['end']:9.1f} "
            f"{b12['dd']:6.1f} {b12['sl_rate']:5.1f} {b12['win']:5.1f} {c['green']} {b12['blew']}"
        )
        lines.append(row)
        print(row, flush=True)

    # highlight: live-parity (Top3 / 5x / SL10%) + best few
    lines.append("")
    lines.append("=== 现网同参（Top3 / 5x / SL10%）===")
    for sname in ("fade_short_gain", "mom_long_gain"):
        hit = next(
            (
                c
                for c in configs
                if c["strategy"] == sname and c["top_n"] == 3 and c["lever"] == 5.0 and c["sl"] == 0.10
            ),
            None,
        )
        if not hit:
            lines.append(f"  {sname}: no data")
            continue
        b = hit["12m"]
        lines.append(
            f"  {sname}: 1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} "
            f"6m={hit['6m']['end']:.1f} 12m={b['end']:.1f} (pnl={b['pnl']:+.1f}) "
            f"dd={b['dd']}% win={b['win']}% sl={b['sl_rate']}% trades={b['trade']} blew={b['blew']}"
        )

    lines.append("")
    lines.append("=== 相对最好 Top8（按绿窗→存活→DD→终值）===")
    for c in configs[:8]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        b = c["12m"]
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} | "
            f"g={c['green']}/4 12m={b['end']:.1f} pnl={b['pnl']:+.1f} dd={b['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f} 6m={c['6m']['end']:.1f}"
        )

    stable = [c for c in configs if c["green"] >= 4 and c["12m"]["end"] > EQ0 and not c["12m"]["blew"]]
    lines.append("")
    lines.append(f"=== 4/4 全绿稳定配置: {len(stable)} 个 ===")
    if not stable:
        lines.append("  （无）")
    else:
        for c in stable[:10]:
            sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
            lines.append(
                f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} "
                f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}%"
            )

    # recent 30d detail for live-parity fade + mom
    lines.append("")
    lines.append("=== 近30个交易日明细（现网同参 Top3/5x/SL10%）===")
    for sname in ("fade_short_gain", "mom_long_gain"):
        hit = next(
            (
                c
                for c in configs
                if c["strategy"] == sname and c["top_n"] == 3 and c["lever"] == 5.0 and c["sl"] == 0.10
            ),
            None,
        )
        if not hit:
            continue
        daily = hit["12m"].get("daily") or []
        tail = daily[-30:]
        lines.append(f"-- {sname} last {len(tail)} days --")
        for r in tail:
            lines.append(f"  {r['day']} pnl={r['pnl']:+7.2f} eq={r['eq']:.1f}")

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    # strip daily from json dump of all configs except keep for live-parity
    slim = []
    for c in configs:
        cc = {k: v for k, v in c.items() if k != "12m"}
        b12 = {k: v for k, v in c["12m"].items() if k != "daily"}
        cc["12m"] = b12
        slim.append(cc)
    OUT.write_text(
        json.dumps(
            {
                "hour_bj": HOUR,
                "equity0": EQ0,
                "gates": g.GATES,
                "stable_count": len(stable),
                "live_parity": [
                    next(
                        x
                        for x in slim
                        if x["strategy"] == s and x["top_n"] == 3 and x["lever"] == 5 and x["sl"] == 0.1
                    )
                    for s in ("fade_short_gain", "mom_long_gain")
                ],
                "top8": slim[:8],
                "all": slim,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines[-40:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
