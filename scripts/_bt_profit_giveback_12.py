#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随机12段一年 · 盈利后反抽（现网最近似固定500）。

两层口径:
  A. 日级: 今日绿 → 次日红；以及次日回吐超过今日盈利的比例
  B. 腿级: 持有路径先有浮盈(MFE) 再以亏损/止损结束（短: 先跌后涨回吐）
"""
from __future__ import annotations

import json
import random
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_TXT = ROOT / "runs" / "bt_flows" / "profit_giveback_12.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "profit_giveback_12.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
COOL = 0.40
N_SAMPLES = 12
SEED = 20260815
YEAR_MS = 365 * 24 * 3600 * 1000
MIN_BARS = 200
MIN_LEGS_YEAR = 80
DAYS_1Y = 365
# short was "in profit" if downside MFE reached this
MFE_THS = (0.02, 0.05, 0.08)


def load_deny() -> set[str]:
    raw = json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))
    return set(raw.get("instruments") or [])


def all_universe() -> list[str]:
    items = json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8")).get(
        "instruments"
    ) or []
    return [x["instId"] for x in items]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_legs(panel: dict) -> list[dict]:
    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def session_budget(base_eq: float, hour: int, day: str, day_used: dict[str, float]) -> float:
    n_win = 2 if int(hour) == 0 else 1
    budget = max(0.0, float(base_eq) * FRAC) / float(n_win)
    if int(hour) == 1:
        leftover = max(0.0, float(base_eq) * FRAC - float(day_used.get(day) or 0.0))
        budget = min(budget, leftover)
    return budget


def run_window(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    recent: list[float] = []
    day_used: dict[str, float] = {}
    by_day: dict[str, float] = defaultdict(float)
    traded_days: set[str] = set()

    # leg-level giveback counters
    n_legs = 0
    n_exit_loss = 0
    n_exit_sl = 0
    # mfe_th -> {had_mfe, giveback_loss, giveback_sl}
    mfe_stats = {
        th: {"had": 0, "to_loss": 0, "to_sl": 0, "to_flat_or_win": 0} for th in MFE_THS
    }

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        n_sl = 0
        rets = []
        reasons = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            reasons.append(reason)
            n_sl += int(reason == "sl")
            m = d.leg_metrics(x["o"], x["h"], x["l"], x["c"], "sell")
            mfe = float(m["mfe"])
            eod = float(m["eod"])
            # economic exit: if SL, ret=-sl; else eod
            exit_ret = -SL if reason == "sl" else eod
            n_legs += 1
            if exit_ret < 0:
                n_exit_loss += 1
            if reason == "sl":
                n_exit_sl += 1
            for th in MFE_THS:
                if mfe + 1e-12 < th:
                    continue
                mfe_stats[th]["had"] += 1
                if reason == "sl":
                    mfe_stats[th]["to_sl"] += 1
                    mfe_stats[th]["to_loss"] += 1
                elif exit_ret < 0:
                    mfe_stats[th]["to_loss"] += 1
                else:
                    mfe_stats[th]["to_flat_or_win"] += 1

        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        day = str(grp[0]["day"])
        hour = int(grp[0].get("bj_hour") or 0)
        if past5 is not None and past5 >= COOL:
            continue
        budget = session_budget(EQ0, hour, day, day_used)
        margin = budget / max(len(grp), 1)
        notional = margin * LEVER
        pnl = sum(notional * r - notional * FEE * 2 for r in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + budget
        by_day[day] += pnl
        traded_days.add(day)

    series = [(d, round(by_day[d], 4)) for d in sorted(traded_days)]

    # day-level: win then next loss / giveback > win
    n_win = 0
    n_win_then_loss = 0
    n_win_then_full_giveback = 0  # next loss magnitude >= prev win
    n_win_then_win = 0
    giveback_ratios = []  # next_pnl / prev_pnl when prev>0 and next<0 (negative)

    for i in range(len(series) - 1):
        p0 = series[i][1]
        p1 = series[i + 1][1]
        if p0 <= 0:
            continue
        n_win += 1
        if p1 < 0:
            n_win_then_loss += 1
            giveback_ratios.append(p1 / p0)  # negative
            if abs(p1) + 1e-9 >= p0:
                n_win_then_full_giveback += 1
        elif p1 > 0:
            n_win_then_win += 1

    # baseline next loss
    base_n = max(0, len(series) - 1)
    base_loss = sum(1 for i in range(base_n) if series[i + 1][1] < 0)

    def pct(a: int, b: int) -> float:
        return round(100.0 * a / b, 1) if b else 0.0

    mfe_out = {}
    for th, st in mfe_stats.items():
        had = st["had"]
        mfe_out[f"mfe>={th:.0%}"] = {
            "had": had,
            "to_loss": st["to_loss"],
            "to_sl": st["to_sl"],
            "pct_to_loss": pct(st["to_loss"], had),
            "pct_to_sl": pct(st["to_sl"], had),
            "pct_keep_green": pct(st["to_flat_or_win"], had),
        }

    return {
        "n_trade_days": len(series),
        "n_legs": n_legs,
        "leg_exit_loss_pct": pct(n_exit_loss, n_legs),
        "leg_exit_sl_pct": pct(n_exit_sl, n_legs),
        "day": {
            "n_win_days_with_next": n_win,
            "win_then_loss_n": n_win_then_loss,
            "win_then_loss_pct": pct(n_win_then_loss, n_win),
            "win_then_win_pct": pct(n_win_then_win, n_win),
            "full_giveback_n": n_win_then_full_giveback,
            "full_giveback_pct": pct(n_win_then_full_giveback, n_win),
            # among win→loss only: how often next loss >= prev win
            "full_giveback_among_reversals_pct": pct(n_win_then_full_giveback, n_win_then_loss),
            "base_next_loss_pct": pct(base_loss, base_n),
            "delta_vs_base": round(pct(n_win_then_loss, n_win) - pct(base_loss, base_n), 1),
            "avg_giveback_ratio": round(sum(giveback_ratios) / len(giveback_ratios), 2)
            if giveback_ratios
            else 0.0,
        },
        "leg_mfe_giveback": mfe_out,
    }


def med(xs: list[float]) -> float:
    ys = sorted(xs)
    n = len(ys)
    if not n:
        return 0.0
    if n % 2:
        return ys[n // 2]
    return (ys[n // 2 - 1] + ys[n // 2]) / 2


def main() -> int:
    deny = load_deny()
    now = datetime.now(BJ)
    t_end = int(now.timestamp() * 1000)

    print(f"deny={len(deny)} seed={SEED}", flush=True)
    panel = load_panel(all_universe())
    legs_all = build_legs(panel)
    legs = [x for x in legs_all if x["inst"] not in deny]
    print(f"panel={len(panel)} after_deny={len(legs)}", flush=True)

    t0_1y = int((now - timedelta(days=DAYS_1Y)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0_1y / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")
    a1y = run_window(legs_all, t0=t0_1y, t1=t_end, skip=deny)

    ts_list = sorted({x["ts"] for x in legs})
    data_lo, data_hi = ts_list[0], ts_list[-1]
    latest_start = min(t_end, data_hi + 86_400_000) - YEAR_MS
    rng = random.Random(SEED)
    candidates = []
    tries = 0
    while len(candidates) < N_SAMPLES * 8 and tries < 5000:
        tries += 1
        t0s = rng.randint(data_lo, latest_start)
        n = sum(1 for x in legs if t0s <= x["ts"] < t0s + YEAR_MS)
        if n < MIN_LEGS_YEAR:
            continue
        if any(abs(t0s - c) < 30 * 86_400_000 for c in candidates):
            continue
        candidates.append(t0s)
    rng.shuffle(candidates)
    starts = sorted(candidates[:N_SAMPLES])

    lines = [
        "盈利后反抽 · 现网最近似固定500 · seed=20260815",
        "A日级: 绿日→次日红；全回吐=次日亏损额≥今日盈利额",
        "B腿级: 空单路径MFE先达标，最终仍亏损/打SL（先赚后吐）",
        "",
        f"=== 近1年 {d0} → {d1} ===",
        f"绿日有下一交易日 n={a1y['day']['n_win_days_with_next']}",
        f"  绿→次日红: {a1y['day']['win_then_loss_pct']}%  "
        f"(无条件次日红 {a1y['day']['base_next_loss_pct']}%  Δ={a1y['day']['delta_vs_base']:+.1f})",
        f"  绿→次日绿: {a1y['day']['win_then_win_pct']}%",
        f"  全回吐(次日亏≥今日赚)/绿日: {a1y['day']['full_giveback_pct']}%  "
        f"占反抽日: {a1y['day']['full_giveback_among_reversals_pct']}%",
        f"  反抽时 次日/今日 均值比: {a1y['day']['avg_giveback_ratio']}",
        f"腿退出亏损率={a1y['leg_exit_loss_pct']}%  打SL率={a1y['leg_exit_sl_pct']}%",
    ]
    for k, v in a1y["leg_mfe_giveback"].items():
        lines.append(
            f"  {k}: 先浮盈n={v['had']} →终亏{v['pct_to_loss']}% 其中SL{v['pct_to_sl']}% "
            f"仍收绿{v['pct_keep_green']}%"
        )

    lines.extend(
        [
            "",
            f"=== 随机{N_SAMPLES}段一年 ===",
            f"{'#':>2} {'start':10s} {'end':10s} {'绿→红%':>7} {'基红%':>6} {'Δ':>5} "
            f"{'全回吐%':>7} {'MFE5→亏%':>8} {'MFE5→SL%':>8}",
        ]
    )

    samples = []
    for i, t0s in enumerate(starts, 1):
        t1s = t0s + YEAR_MS
        s0 = datetime.fromtimestamp(t0s / 1000, tz=BJ).strftime("%Y-%m-%d")
        s1 = datetime.fromtimestamp(t1s / 1000, tz=BJ).strftime("%Y-%m-%d")
        a = run_window(legs_all, t0=t0s, t1=t1s, skip=deny)
        m5 = a["leg_mfe_giveback"]["mfe>=5%"]
        line = (
            f"{i:2d} {s0} {s1} {a['day']['win_then_loss_pct']:7.1f} "
            f"{a['day']['base_next_loss_pct']:6.1f} {a['day']['delta_vs_base']:+5.1f} "
            f"{a['day']['full_giveback_pct']:7.1f} {m5['pct_to_loss']:8.1f} {m5['pct_to_sl']:8.1f}"
        )
        lines.append(line)
        print(line, flush=True)
        samples.append({"i": i, "start": s0, "end": s1, **a})

    w2l = [s["day"]["win_then_loss_pct"] for s in samples]
    base = [s["day"]["base_next_loss_pct"] for s in samples]
    delta = [s["day"]["delta_vs_base"] for s in samples]
    full = [s["day"]["full_giveback_pct"] for s in samples]
    full_rev = [s["day"]["full_giveback_among_reversals_pct"] for s in samples]
    m5_loss = [s["leg_mfe_giveback"]["mfe>=5%"]["pct_to_loss"] for s in samples]
    m5_sl = [s["leg_mfe_giveback"]["mfe>=5%"]["pct_to_sl"] for s in samples]
    m2_loss = [s["leg_mfe_giveback"]["mfe>=2%"]["pct_to_loss"] for s in samples]
    m8_loss = [s["leg_mfe_giveback"]["mfe>=8%"]["pct_to_loss"] for s in samples]

    # how many years is win→loss "common" (>45% or >base+5)
    n_common = sum(1 for x in w2l if x >= 45)
    n_sticky = sum(1 for x in delta if x >= 3)

    lines.extend(
        [
            "",
            "=== 12段汇总 ===",
            f"绿→次日红  med={med(w2l):.1f}% avg={sum(w2l)/len(w2l):.1f}% "
            f"范围{min(w2l):.1f}~{max(w2l):.1f}  (≥45%的年份 {n_common}/12)",
            f"无条件次日红 med={med(base):.1f}%",
            f"Δ(绿后红-无条件) med={med(delta):+.1f}  "
            f"(≥+3 的年份 {n_sticky}/12，正=赚后更容易反抽)",
            f"全回吐/绿日 med={med(full):.1f}%  占反抽日 med={med(full_rev):.1f}%",
            "",
            f"腿: 曾浮盈≥2% 最终仍亏  med={med(m2_loss):.1f}%",
            f"腿: 曾浮盈≥5% 最终仍亏  med={med(m5_loss):.1f}%  其中打SL med={med(m5_sl):.1f}%",
            f"腿: 曾浮盈≥8% 最终仍亏  med={med(m8_loss):.1f}%",
            "",
            "结论口径: 日级反抽≈无条件则不算「特别多」；腿级先赚后吐看MFE门槛。",
        ]
    )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "seed": SEED,
                "window_1y": {"start": d0, "end": d1, **a1y},
                "samples": samples,
                "summary_12": {
                    "win_then_loss_med": med(w2l),
                    "win_then_loss_avg": sum(w2l) / len(w2l),
                    "base_next_loss_med": med(base),
                    "delta_med": med(delta),
                    "full_giveback_med": med(full),
                    "full_giveback_among_rev_med": med(full_rev),
                    "mfe5_to_loss_med": med(m5_loss),
                    "mfe5_to_sl_med": med(m5_sl),
                    "mfe2_to_loss_med": med(m2_loss),
                    "mfe8_to_loss_med": med(m8_loss),
                    "years_win_then_loss_ge_45": n_common,
                    "years_delta_ge_3": n_sticky,
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines[:18]), flush=True)
    print("\n".join(lines[-16:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
