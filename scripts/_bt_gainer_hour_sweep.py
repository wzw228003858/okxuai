#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep BJ hours for 涨幅榜 strategies (live-parity sizing).

Strategies:
  - fade_short_gain: short TopN prior-day gainers (fade pump)
  - mom_long_gain:   long TopN prior-day gainers (ride momentum)
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
TOP_N = 3
GATES = {
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_down": False,  # for long mom: skip if btc dumping hard
    "skip_btc_up": False,  # for short fade: skip if btc ripping
}
OUT = ROOT / "runs" / "bt_flows" / "gainer_hour_sweep.json"
TXT = ROOT / "runs" / "bt_flows" / "gainer_hour_sweep.txt"


def pass_leg(rr: float, vol: float, disp: float, btc, *, side: str) -> bool:
    if disp < GATES["min_disp"]:
        return False
    ar = abs(rr)
    if ar < GATES["min_abs_ret"] or ar >= GATES["max_abs_ret"]:
        return False
    if vol < GATES["min_vol"]:
        return False
    if side == "sell" and GATES["skip_btc_up"] and btc is not None and btc > 0.01:
        return False
    if side == "buy" and GATES.get("skip_btc_down") and btc is not None and btc < -0.01:
        return False
    return True


def legs_gainers(snaps, bj_hour: int, *, side: str) -> list[dict]:
    """Raw best TopN gainers, then gate-filter."""
    rows = []
    for s in snaps:
        items = sorted(s.rets.items(), key=lambda x: x[1], reverse=True)  # biggest gain first
        if len(items) < 8:
            continue
        vals = list(s.rets.values())
        disp = max(vals) - min(vals)
        btc = s.rets.get("BTC-USDT-SWAP")
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        for inst, rr in items[:TOP_N]:
            if inst not in s.px or inst not in s.exit_px:
                continue
            vol = s.vols.get(inst, 0.0)
            if not pass_leg(rr, vol, disp, btc, side=side):
                continue
            o, h, l, c = s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst]
            rows.append(
                {
                    "ts": s.ts,
                    "day": dt.strftime("%Y-%m-%d"),
                    "bj_hour": bj_hour,
                    "inst": inst,
                    "side": side,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "rank_ret": rr,
                    "vol": vol,
                    "dispersion": disp,
                }
            )
    return rows


def simulate(legs, *, n_win: int) -> dict:
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_trade = n_sl = wins = 0
    blew = False
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(max(1, n_win))
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], x["side"], SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        dd = (peak - eq) / peak * 100 if peak else 0
        max_dd = max(max_dd, dd)
        wins += int(pnl > 0)
        n_trade += 1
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
    }


def windows(days):
    days = sorted(days)
    return {
        "1m": set(days[-30:] if len(days) > 30 else days),
        "3m": set(days[-90:] if len(days) > 90 else days),
        "6m": set(days[-180:] if len(days) > 180 else days),
        "12m": set(days[-365:] if len(days) > 365 else days),
    }


def score(block) -> tuple:
    """Prefer: 12m survives & profitable, more green windows, lower DD, higher 12m end."""
    b12 = block["12m"]
    green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
    alive12 = 1 if (b12["end"] >= EQ0 * 0.9 and not b12["blew"]) else 0
    profit12 = 1 if b12["end"] > EQ0 else 0
    return (alive12, profit12, green, -b12["dd"], b12["end"], block["3m"]["end"])


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    snap_cache = {}
    for h in range(24):
        print(f"  snaps H{h:02d}…", flush=True)
        snap_cache[h] = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)

    strategies = [
        ("fade_short_gain", "sell"),  # 空涨幅榜
        ("mom_long_gain", "buy"),  # 多涨幅榜
    ]
    # single hours + common dual pairs
    hour_sets = [(h,) for h in range(24)]
    hour_sets += [
        (0, 1),
        (1, 2),
        (2, 3),
        (8, 9),
        (12, 13),
        (16, 17),
        (20, 21),
        (22, 23),
    ]

    results = {}
    ranked = []

    for sname, side in strategies:
        print(f"\n=== {sname} ({side}) ===", flush=True)
        print(
            f"{'hours':10s} {'1m':>10} {'3m':>10} {'6m':>10} {'12m':>10} "
            f"{'12dd':>6} {'12sl%':>6} {'win%':>5} {'g':>2} blew",
            flush=True,
        )
        for hours in hour_sets:
            legs = []
            for h in hours:
                legs.extend(legs_gainers(snap_cache[h], h, side=side))
            if not legs:
                continue
            days = {x["day"] for x in legs}
            wins = windows(days)
            block = {}
            for wname, keepd in wins.items():
                wlegs = [x for x in legs if x["day"] in keepd]
                block[wname] = simulate(wlegs, n_win=len(hours))
            key = f"{sname}|H{'+'.join(f'{h:02d}' for h in hours)}"
            results[key] = {
                "strategy": sname,
                "side": side,
                "hours": list(hours),
                **block,
            }
            sc = score(block)
            ranked.append((sc, key, block))
            b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
            green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
            label = "+".join(f"{h:02d}" for h in hours)
            print(
                f"H{label:8s} {b1['end']:10.1f} {b3['end']:10.1f} {b6['end']:10.1f} {b12['end']:10.1f} "
                f"{b12['dd']:6.1f} {b12['sl_rate']:5.1f}% {b12['win']:5.1f} {green:2d} {b12['blew']}",
                flush=True,
            )

    ranked.sort(reverse=True)

    # stable = 4/4 green windows, 12m end > eq0, not blew
    stable = []
    for sc, key, block in ranked:
        green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
        if green >= 4 and block["12m"]["end"] > EQ0 and not block["12m"]["blew"]:
            stable.append((key, block, sc))

    lines = [
        "涨幅榜时段扫描（现网对齐仓位）",
        f"规则: Top{TOP_N} 涨幅 → gate(disp≥8%, vol≥20M, abs 3%~30%), {LEVER}x, SL{SL*100:.0f}%, equity*0.95/n_win",
        "fade_short_gain=空涨幅榜 | mom_long_gain=多涨幅榜",
        "",
        "=== 稳定盈利（1m/3m/6m/12m 全绿且12m未爆）===",
    ]
    if not stable:
        lines.append("（无：没有任何配置 4/4 全绿）")
        lines.append("")
        lines.append("=== 相对最稳 Top20（优先12m存活+盈利窗数）===")
        for sc, key, block in ranked[:20]:
            green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
            b = block["12m"]
            lines.append(
                f"{key:40s} green={green}/4 12m_end={b['end']:.1f} dd={b['dd']}% "
                f"sl={b['sl_rate']}% win={b['win']}% "
                f"1m={block['1m']['end']:.1f} 3m={block['3m']['end']:.1f} 6m={block['6m']['end']:.1f}"
            )
    else:
        for key, block, sc in stable[:30]:
            b = block["12m"]
            lines.append(
                f"{key:40s} 12m_end={b['end']:.1f} dd={b['dd']}% sl={b['sl_rate']}% win={b['win']}% "
                f"1m={block['1m']['end']:.1f} 3m={block['3m']['end']:.1f} 6m={block['6m']['end']:.1f}"
            )

    # best fade vs mom summary
    lines.append("")
    lines.append("=== 各策略 Top5 ===")
    for sname, _ in strategies:
        sub = [(sc, k, b) for sc, k, b in ranked if k.startswith(sname)]
        lines.append(f"-- {sname} --")
        for sc, key, block in sub[:5]:
            green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
            b = block["12m"]
            lines.append(
                f"  {key:38s} g={green}/4 12m={b['end']:.1f} dd={b['dd']}% "
                f"1m={block['1m']['end']:.1f} 3m={block['3m']['end']:.1f}"
            )

    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps(
            {
                "equity0": EQ0,
                "lever": LEVER,
                "sl": SL,
                "gates": GATES,
                "stable_count": len(stable),
                "top20": [
                    {
                        "key": k,
                        "score": list(sc),
                        "1m": b["1m"],
                        "3m": b["3m"],
                        "6m": b["6m"],
                        "12m": b["12m"],
                    }
                    for sc, k, b in ranked[:20]
                ],
                "stable": [
                    {"key": k, "1m": b["1m"], "3m": b["3m"], "6m": b["6m"], "12m": b["12m"]}
                    for k, b, sc in stable[:40]
                ],
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
