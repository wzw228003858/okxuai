#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网实盘最近似回测（board crush F + cool）。

对齐 live_board_crush / recommend_F_sl10:
  - BJ 00+01 crush_short_lose：raw Top3 → gate
  - 持有至次日同小时（~24h，两窗可叠仓）
  - 5x / SL10% / fee 5bp RT
  - 仓位: equity*0.95 / 2窗 / n_legs（max_margin=0）
  - cool: past5 会话 SL腿占比≥40% → 跳过开仓，但影子计入 past5（与实盘一致）
  - eq<50 停开

已知差距（无法 100% 复刻）:
  - 成交额: BT=1H 累加；实盘=ticker volCcy24h
  - 排名 close/close 用 entry 小时已收盘路径（轻微前视，同 build_snaps）
  - 无资金费/滑点/延迟进场/补仓/API失败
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

OUT = ROOT / "runs" / "bt_flows" / "live_prod_closest.json"
TXT = ROOT / "runs" / "bt_flows" / "live_prod_closest.txt"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
TOP_N = 3
HOURS = (0, 1)
COOL_THR = 0.40
GATES = la.GATES


def session_outcome(grp: list[dict]) -> tuple[float, int, int, list[tuple[float, str]]]:
    """Return (pnl_ret_sum_notional_unit, n_sl, n_legs, per-leg (ret, reason))."""
    legs_out = []
    n_sl = 0
    for x in grp:
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        legs_out.append((ret, reason))
        n_sl += int(reason == "sl")
    return legs_out, n_sl, len(grp)


def simulate(
    legs: list[dict],
    *,
    eq0: float,
    cool: bool,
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
    wins = n_sess = n_sl = n_skip = n_shadow = 0
    curve: list[dict] = []
    recent_sl: list[float] = []  # includes shadow outcomes when cool

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = grp[0].get("bj_hour")
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            break
        if eq < 50:
            # still advance shadow past5 so cool can recover? live stops entries when eq low
            # but process may still run — skip trading
            continue

        leg_rets, sess_sl, n_legs = session_outcome(grp)
        sl_frac = sess_sl / n_legs if n_legs else 0.0

        past5 = (sum(recent_sl[-5:]) / 5.0) if len(recent_sl) >= 5 else None
        cool_block = bool(cool and past5 is not None and past5 >= cool_thr)

        if cool_block:
            # shadow: no PnL, but past5 rolls with counterfactual SL
            n_skip += 1
            n_shadow += 1
            recent_sl.append(sl_frac)
            curve.append(
                {
                    "day": day,
                    "hour": hour,
                    "eq": round(eq, 2),
                    "pnl": 0.0,
                    "n": n_legs,
                    "sl_frac": round(sl_frac, 3),
                    "past5": None if past5 is None else round(past5, 3),
                    "action": "cool_skip",
                }
            )
            continue

        budget = eq * FRAC / float(N_WIN)
        margin = budget / n_legs
        pnl = 0.0
        for ret, reason in leg_rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")

        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        recent_sl.append(sl_frac)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100)
        curve.append(
            {
                "day": day,
                "hour": hour,
                "eq": round(eq, 2),
                "pnl": round(pnl, 2),
                "n": n_legs,
                "sl_frac": round(sl_frac, 3),
                "past5": None if past5 is None else round(past5, 3),
                "action": "trade",
            }
        )
        if eq <= 0:
            blew = True
            blew_day = day
            eq = 0.0
            break

    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100, 2) if eq0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak_eq": round(peak, 2),
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / n_sess * 100, 1) if n_sess else 0,
        "n_trade_sessions": n_sess,
        "n_cool_skip": n_skip,
        "n_sl_legs": n_sl,
        "cool": cool,
        "range": f"{curve[0]['day']}->{curve[-1]['day']}" if curve else "-",
        "curve_tail": curve[-20:],
        "curve_head": curve[:8],
    }


def main() -> int:
    print("loading panel + building live-parity legs…", flush=True)
    panel = d.load_panel()
    legs: list[dict] = []
    for h in HOURS:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, TOP_N, GATES))
    days = sorted({x["day"] for x in legs})
    print(f"legs={len(legs)} days={len(days)} range={days[0]}->{days[-1]}", flush=True)

    def slice_legs(n: int | None = None, *, calendar: bool = False):
        if n is None:
            return legs
        if calendar:
            last_ts = max(x["ts"] for x in legs)
            cut = last_ts - n * 24 * 3600 * 1000
            return [x for x in legs if x["ts"] >= cut]
        keep = set(days[-n:] if len(days) > n else days)
        return [x for x in legs if x["day"] in keep]

    windows = [
        ("1m", 30, False),
        ("3m", 90, False),
        ("6m", 180, False),
        ("12m", 365, False),
        ("12m_cal", 365, True),
        ("full", None, False),
    ]

    report = {
        "name": "live_prod_closest",
        "parity": {
            "hours": list(HOURS),
            "pick": "raw_top3_then_gate",
            "hold": "next_same_bj_hour_~24h_overlap_ok",
            "sl": SL,
            "lever": LEVER,
            "sizing": "equity*0.95/2/n_legs",
            "fee_rt": FEE * 2,
            "cool": f"past5_sl_frac>={COOL_THR} skip+shadow",
            "eq_stop": 50,
            "funding": False,
            "gaps": [
                "vol: candle-sum vs live ticker volCcy24h",
                "no funding / slippage / late entry / topup",
                "rank uses build_snaps (entry-hour path to next same hour)",
            ],
        },
        "gates": GATES,
        "with_cool": {},
        "no_cool": {},
    }

    lines = [
        "现网实盘最近似回测（F · BJ00+01 · 空跌幅 Top3 · 5x · SL10% · 权益÷2窗）",
        "cool: past5 SL腿占比≥40% 跳过，影子仍计入 past5",
        f"本金 {EQ0}U | fee RT {FEE*2:.4f} | eq<50 停开",
        f"样本腿 {len(legs)} / 日 {len(days)} ({days[0]}→{days[-1]})",
        "",
        f"{'win':8s} {'cool':5s} {'end':>10} {'pnl':>10} {'dd%':>7} {'min':>8} "
        f"{'peak':>10} {'tr':>4} {'skip':>4} {'win%':>5} blew",
    ]

    print(lines[-1], flush=True)
    for lab, n, cal in windows:
        wlegs = slice_legs(n, calendar=cal)
        for cool in (True, False):
            r = simulate(wlegs, eq0=EQ0, cool=cool)
            key = "with_cool" if cool else "no_cool"
            report[key][lab] = {k: v for k, v in r.items() if k not in ("curve_tail", "curve_head")}
            report[key][lab]["curve_tail"] = r["curve_tail"]
            row = (
                f"{lab:8s} {'Y' if cool else 'N':5s} {r['equity_end']:10.1f} {r['pnl']:10.1f} "
                f"{r['dd']:7.1f} {r['min_eq']:8.1f} {r['peak_eq']:10.1f} "
                f"{r['n_trade_sessions']:4d} {r['n_cool_skip']:4d} {r['win_sess_pct']:5.1f} {r['blew']}"
            )
            lines.append(row)
            print(row, flush=True)

    # highlight
    yc = report["with_cool"]
    nc = report["no_cool"]
    lines.extend(
        [
            "",
            "=== 现网开启 cool（应对齐实盘）===",
            f"  近1月: 期末 {yc['1m']['equity_end']:.1f}  pnl={yc['1m']['pnl']:+.1f}  "
            f"DD={yc['1m']['dd']}%  交易{yc['1m']['n_trade_sessions']}/跳过{yc['1m']['n_cool_skip']}",
            f"  近3月: 期末 {yc['3m']['equity_end']:.1f}  pnl={yc['3m']['pnl']:+.1f}  "
            f"DD={yc['3m']['dd']}%  交易{yc['3m']['n_trade_sessions']}/跳过{yc['3m']['n_cool_skip']}",
            f"  近6月: 期末 {yc['6m']['equity_end']:.1f}  pnl={yc['6m']['pnl']:+.1f}  "
            f"DD={yc['6m']['dd']}%",
            f"  近1年: 期末 {yc['12m']['equity_end']:.1f}  pnl={yc['12m']['pnl']:+.1f}  "
            f"DD={yc['12m']['dd']}%  min={yc['12m']['min_eq']:.1f}  blew={yc['12m']['blew']}",
            "",
            "=== 对照：无 cool ===",
            f"  近1月: 期末 {nc['1m']['equity_end']:.1f}  pnl={nc['1m']['pnl']:+.1f}  DD={nc['1m']['dd']}%",
            f"  近3月: 期末 {nc['3m']['equity_end']:.1f}  pnl={nc['3m']['pnl']:+.1f}  DD={nc['3m']['dd']}%",
            f"  近1年: 期末 {nc['12m']['equity_end']:.1f}  pnl={nc['12m']['pnl']:+.1f}  "
            f"DD={nc['12m']['dd']}%  min={nc['12m']['min_eq']:.1f}  blew={nc['12m']['blew']}",
            "",
            "=== 近1年路径尾部（cool=Y）===",
        ]
    )
    for c in yc["12m"].get("curve_tail") or []:
        lines.append(
            f"  {c['day']} H{c['hour']:02d} {c['action']:10s} "
            f"pnl={c['pnl']:+8.2f} eq={c['eq']:.1f} sl={c['sl_frac']} past5={c['past5']}"
        )

    lines.extend(
        [
            "",
            "差距说明:",
            "  - 成交额口径不同 → 选股可能与实盘不完全一致（如 8/9 H/ESP）",
            "  - 无资金费、滑点、00:16 迟到进场、补仓",
            "  - 纸面复利峰值不可当真；看 DD / min_eq / blew 更重要",
        ]
    )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "\n".join(lines[-30:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
