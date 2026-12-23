#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小号：主号冷却跳空时，对原跌幅榜空单标的改做多。

信号源与主号一致（BJ00+01 Top3 losers→gate）：
  - past5 空单 SL腿占比 ≥40% → 主号 cool_skip
  - 小号仅在这些会话开多（同标的、同持有至次日同小时）
  - past5 仍按「若做空」的影子 SL 滚动（跟主号冷却逻辑，不跟小号多单结果）
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "cool_flip_long_alt.json"
TXT = ROOT / "runs" / "bt_flows" / "cool_flip_long_alt.txt"

FRAC = 0.95
N_WIN = 2
FEE = 0.0005
TOP_N = 3
HOURS = (0, 1)
COOL_THR = 0.40
SL = 0.10
GATES = la.GATES


def short_sl_frac(grp: list[dict]) -> float:
    n_sl = 0
    for x in grp:
        _, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        n_sl += int(reason == "sl")
    return n_sl / len(grp) if grp else 0.0


def long_leg_rets(grp: list[dict]) -> list[tuple[float, str]]:
    out = []
    for x in grp:
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "buy", SL)
        ret = max(-0.25, min(0.25, ret))
        out.append((ret, reason))
    return out


def simulate_flip(
    legs: list[dict],
    *,
    eq0: float,
    lever: float,
    cool_thr: float = COOL_THR,
) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)

    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    wins = n_trade = n_sl = n_idle = 0
    recent_short_sl: list[float] = []
    curve: list[dict] = []

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = grp[0].get("bj_hour")
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            break

        # cool signal from main short counterfactual
        s_frac = short_sl_frac(grp)
        past5 = (sum(recent_short_sl[-5:]) / 5.0) if len(recent_short_sl) >= 5 else None
        cool_block = past5 is not None and past5 >= cool_thr
        # always roll short shadow for cool clock
        recent_short_sl.append(s_frac)

        if not cool_block:
            n_idle += 1
            curve.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "idle",
                    "pnl": 0.0,
                    "eq": round(eq, 2),
                    "past5": None if past5 is None else round(past5, 3),
                    "short_sl_frac": round(s_frac, 3),
                }
            )
            continue

        if eq < 50:
            continue

        leg_rets = long_leg_rets(grp)
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        sess_sl = 0
        for ret, reason in leg_rets:
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            sess_sl += int(reason == "sl")
            n_sl += int(reason == "sl")

        eq += pnl
        n_trade += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100)
        curve.append(
            {
                "day": day,
                "hour": hour,
                "action": "long_flip",
                "pnl": round(pnl, 2),
                "eq": round(eq, 2),
                "n": len(grp),
                "long_sl": sess_sl,
                "past5": round(past5, 3) if past5 is not None else None,
                "short_sl_frac": round(s_frac, 3),
                "insts": [x["inst"] for x in grp],
            }
        )
        if eq <= 0:
            blew = True
            blew_day = day
            eq = 0.0
            break

    traded = [c for c in curve if c["action"] == "long_flip"]
    return {
        "equity0": eq0,
        "lever": lever,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak_eq": round(peak, 2),
        "blew": blew,
        "blew_day": blew_day,
        "n_long_sessions": n_trade,
        "n_idle_sessions": n_idle,
        "n_sl_legs": n_sl,
        "win_sess_pct": round(wins / n_trade * 100, 1) if n_trade else 0,
        "range": f"{curve[0]['day']}->{curve[-1]['day']}" if curve else "-",
        "curve_tail": traded[-15:],
        "last_trades": traded[-8:],
    }


def main() -> int:
    print("building live-parity loser legs…", flush=True)
    panel = d.load_panel()
    legs: list[dict] = []
    for h in HOURS:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, TOP_N, GATES))
    days = sorted({x["day"] for x in legs})
    print(f"legs={len(legs)} days={len(days)} {days[0]}->{days[-1]}", flush=True)

    def slice_legs(n: int | None):
        if n is None:
            return legs
        keep = set(days[-n:] if len(days) > n else days)
        return [x for x in legs if x["day"] in keep]

    # 小号本金候选 + 杠杆
    books = [
        (100.0, 5.0),
        (200.0, 5.0),
        (500.0, 5.0),
        (100.0, 2.0),
        (200.0, 2.0),
        (100.0, 1.0),
    ]
    windows = [("1m", 30), ("3m", 90), ("6m", 180), ("12m", 365), ("full", None)]

    lines = [
        "小号策略：主号冷却期（past5空单SL腿≥40%）对原跌幅榜空单标的改做多",
        "持有/门控/拆窗仓位同现网；past5 用空单影子滚动（不跟多单）",
        f"SL={SL*100:.0f}%（多单向下）| fee RT={FEE*2}",
        "",
        f"{'book':12s} {'win':6s} {'end':>10} {'pnl':>10} {'dd%':>7} {'min':>8} "
        f"{'peak':>10} {'long':>4} {'idle':>5} {'win%':>5} blew",
    ]
    print(lines[-1], flush=True)

    report = {"method": lines[0], "cool_thr": COOL_THR, "results": {}}
    for eq0, lever in books:
        key = f"eq{int(eq0)}_L{int(lever)}"
        report["results"][key] = {}
        for lab, n in windows:
            wlegs = slice_legs(n)
            r = simulate_flip(wlegs, eq0=eq0, lever=lever)
            report["results"][key][lab] = {k: v for k, v in r.items() if k not in ("curve_tail", "last_trades")}
            report["results"][key][lab]["last_trades"] = r["last_trades"]
            row = (
                f"{key:12s} {lab:6s} {r['equity_end']:10.1f} {r['pnl']:10.1f} "
                f"{r['dd']:7.1f} {r['min_eq']:8.1f} {r['peak_eq']:10.1f} "
                f"{r['n_long_sessions']:4d} {r['n_idle_sessions']:5d} "
                f"{r['win_sess_pct']:5.1f} {r['blew']}"
            )
            lines.append(row)
            if lab in ("1m", "3m", "12m") and (eq0, lever) in ((100, 5), (200, 5), (100, 2), (500, 5)):
                print(row, flush=True)

    # focus block for recommended small book
    focus = report["results"]["eq100_L5"]
    lines.extend(
        [
            "",
            "=== 推荐看：小号 100U · 5x ===",
            f"  近1月: 期末 {focus['1m']['equity_end']:.1f}  pnl={focus['1m']['pnl']:+.1f}  "
            f"DD={focus['1m']['dd']}%  做多会话={focus['1m']['n_long_sessions']}  "
            f"胜率={focus['1m']['win_sess_pct']}%",
            f"  近3月: 期末 {focus['3m']['equity_end']:.1f}  pnl={focus['3m']['pnl']:+.1f}  "
            f"DD={focus['3m']['dd']}%  做多会话={focus['3m']['n_long_sessions']}",
            f"  近6月: 期末 {focus['6m']['equity_end']:.1f}  pnl={focus['6m']['pnl']:+.1f}  "
            f"DD={focus['6m']['dd']}%",
            f"  近1年: 期末 {focus['12m']['equity_end']:.1f}  pnl={focus['12m']['pnl']:+.1f}  "
            f"DD={focus['12m']['dd']}%  min={focus['12m']['min_eq']:.1f}  "
            f"做多={focus['12m']['n_long_sessions']}  blew={focus['12m']['blew']}",
            "",
            "=== 对照 200U·5x / 100U·2x / 500U·5x 近1年 ===",
        ]
    )
    for k in ("eq200_L5", "eq100_L2", "eq500_L5", "eq100_L1"):
        r = report["results"][k]["12m"]
        lines.append(
            f"  {k}: 期末 {r['equity_end']:.1f} pnl={r['pnl']:+.1f} DD={r['dd']}% "
            f"min={r['min_eq']:.1f} long={r['n_long_sessions']} win={r['win_sess_pct']}% blew={r['blew']}"
        )

    lines.append("")
    lines.append("=== 近1月做多会话明细（100U·5x）===")
    r1 = simulate_flip(slice_legs(30), eq0=100.0, lever=5.0)
    for c in r1["curve_tail"]:
        if c["action"] != "long_flip":
            continue
        lines.append(
            f"  {c['day']} H{c['hour']:02d} pnl={c['pnl']:+7.2f} eq={c['eq']:.1f} "
            f"past5={c['past5']} shortSL={c['short_sl_frac']} longSL={c['long_sl']} "
            f"{','.join(i.split('-')[0] for i in c.get('insts', []))}"
        )

    # vs main cool-skip count sanity
    main_skips_12m = focus["12m"]["n_long_sessions"]
    lines.extend(
        [
            "",
            f"近1年冷却触发做多次数: {main_skips_12m}（应≈主号 cool_skip）",
            "注意: 冷却期=主号空单高止损阶段，反手做多是赌反弹；样本偏少、路径依赖强。",
        ]
    )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "\n".join(lines[-35:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
