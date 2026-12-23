#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""亏损日后次日盈亏概率 · 现网最近似固定仓位。

1) 近1年滚动窗口
2) 随机12段连续一年（同 seed 20260815）
口径: 北京日历日合计 pnl；只看「有交易」的相邻交易日（中间无交易日跳过）。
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
OUT_TXT = ROOT / "runs" / "bt_flows" / "loss_day_next_day.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "loss_day_next_day.json"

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


def daily_pnls(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> list[tuple[str, float]]:
    """Return sorted (day, pnl) for days with at least one trade session."""
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    recent: list[float] = []
    day_used: dict[str, float] = {}
    by_day: dict[str, float] = defaultdict(float)
    traded_days: set[str] = set()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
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

    return [(d, round(by_day[d], 4)) for d in sorted(traded_days)]


def next_day_stats(series: list[tuple[str, float]], *, after_loss: bool) -> dict:
    """Condition on day i loss/win; look at next traded day i+1 in series."""
    pairs = []
    for i in range(len(series) - 1):
        d0, p0 = series[i]
        d1, p1 = series[i + 1]
        is_loss = p0 < 0
        is_win = p0 > 0
        if after_loss and not is_loss:
            continue
        if (not after_loss) and not is_win:
            continue
        # calendar gap (traded-day sequence may skip cool-only days)
        gap = (
            datetime.strptime(d1, "%Y-%m-%d").date() - datetime.strptime(d0, "%Y-%m-%d").date()
        ).days
        pairs.append({"prev": d0, "next": d1, "prev_pnl": p0, "next_pnl": p1, "gap_days": gap})

    n = len(pairs)
    if not n:
        return {
            "n": 0,
            "next_win": 0,
            "next_loss": 0,
            "next_flat": 0,
            "p_next_win": 0.0,
            "p_next_loss": 0.0,
            "avg_next_pnl": 0.0,
            "med_next_pnl": 0.0,
            "avg_prev_pnl": 0.0,
            "win_loss_ratio": None,
            "gap1_n": 0,
            "gap1_p_win": 0.0,
        }

    nw = sum(1 for x in pairs if x["next_pnl"] > 0)
    nl = sum(1 for x in pairs if x["next_pnl"] < 0)
    nf = n - nw - nl
    nexts = [x["next_pnl"] for x in pairs]
    prevs = [x["prev_pnl"] for x in pairs]
    ys = sorted(nexts)
    med = ys[n // 2] if n % 2 else (ys[n // 2 - 1] + ys[n // 2]) / 2
    gap1 = [x for x in pairs if x["gap_days"] == 1]
    g1n = len(gap1)
    g1w = sum(1 for x in gap1 if x["next_pnl"] > 0)

    return {
        "n": n,
        "next_win": nw,
        "next_loss": nl,
        "next_flat": nf,
        "p_next_win": round(100.0 * nw / n, 1),
        "p_next_loss": round(100.0 * nl / n, 1),
        "avg_next_pnl": round(sum(nexts) / n, 2),
        "med_next_pnl": round(med, 2),
        "avg_prev_pnl": round(sum(prevs) / n, 2),
        "win_loss_ratio": round(nw / nl, 2) if nl else None,
        "gap1_n": g1n,
        "gap1_p_win": round(100.0 * g1w / g1n, 1) if g1n else 0.0,
    }


def fmt_stats(tag: str, s: dict) -> str:
    wlr = s["win_loss_ratio"]
    wlr_s = f"{wlr:.2f}" if wlr is not None else "inf"
    return (
        f"{tag}: n={s['n']}  次日赚={s['p_next_win']}%({s['next_win']})  "
        f"次日亏={s['p_next_loss']}%({s['next_loss']})  "
        f"盈亏样本比={wlr_s}  "
        f"次日均pnl={s['avg_next_pnl']:+.1f} 中位={s['med_next_pnl']:+.1f}  "
        f"日历次日(gap=1) n={s['gap1_n']} 赚概率={s['gap1_p_win']}%"
    )


def main() -> int:
    deny = load_deny()
    now = datetime.now(BJ)
    t_end = int(now.timestamp() * 1000)

    print(f"deny={len(deny)} seed={SEED}", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs_all = build_legs(panel)
    legs = [x for x in legs_all if x["inst"] not in deny]
    print(f"legs_all={len(legs_all)} after_deny={len(legs)}", flush=True)

    # --- recent 1y ---
    t1 = t_end
    t0 = int((now - timedelta(days=DAYS_1Y)).timestamp() * 1000)
    series_1y = daily_pnls(legs_all, t0=t0, t1=t1, skip=deny)
    after_loss_1y = next_day_stats(series_1y, after_loss=True)
    after_win_1y = next_day_stats(series_1y, after_loss=False)
    # unconditional next-day (any traded day -> next)
    base_pairs_n = max(0, len(series_1y) - 1)
    base_win = sum(1 for i in range(base_pairs_n) if series_1y[i + 1][1] > 0)
    base_p = round(100.0 * base_win / base_pairs_n, 1) if base_pairs_n else 0.0

    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    lines = [
        "亏损日后次日盈亏概率 · 现网最近似固定500",
        "规则: Top3→gate deny cool≥40%影子 5x SL10% H00÷2 H01÷1",
        "「次日」= 下一有交易的北京日历日（中间纯冷却/无开仓日跳过）",
        "",
        f"=== 近1年 {d0} → {d1} ===",
        f"有交易日={len(series_1y)}  无条件次日赚钱概率={base_p}% (n={base_pairs_n})",
        fmt_stats("亏损日后", after_loss_1y),
        fmt_stats("盈利日后", after_win_1y),
        "",
        f"=== 随机{N_SAMPLES}段一年 (seed={SEED}) ===",
        f"{'#':>2} {'start':10s} {'end':10s} {'亏后n':>5} {'次日赚%':>7} {'次日亏%':>7} "
        f"{'盈亏比':>6} {'次日均':>8} {'盈后次日赚%':>10}",
    ]

    # random 12
    ts_list = sorted({x["ts"] for x in legs})
    data_lo, data_hi = ts_list[0], ts_list[-1]
    hi_cap = min(t_end, data_hi + 24 * 3600 * 1000)
    latest_start = hi_cap - YEAR_MS
    rng = random.Random(SEED)
    candidates = []
    tries = 0
    while len(candidates) < N_SAMPLES * 8 and tries < 5000:
        tries += 1
        t0s = rng.randint(data_lo, latest_start)
        n = sum(1 for x in legs if t0s <= x["ts"] < t0s + YEAR_MS)
        if n < MIN_LEGS_YEAR:
            continue
        if any(abs(t0s - c) < 30 * 24 * 3600 * 1000 for c in candidates):
            continue
        candidates.append(t0s)
    rng.shuffle(candidates)
    starts = sorted(candidates[:N_SAMPLES])

    samples = []
    for i, t0s in enumerate(starts, 1):
        t1s = t0s + YEAR_MS
        s0 = datetime.fromtimestamp(t0s / 1000, tz=BJ).strftime("%Y-%m-%d")
        s1 = datetime.fromtimestamp(t1s / 1000, tz=BJ).strftime("%Y-%m-%d")
        series = daily_pnls(legs_all, t0=t0s, t1=t1s, skip=deny)
        al = next_day_stats(series, after_loss=True)
        aw = next_day_stats(series, after_loss=False)
        wlr = al["win_loss_ratio"]
        wlr_s = f"{wlr:.2f}" if wlr is not None else "inf"
        line = (
            f"{i:2d} {s0} {s1} {al['n']:5d} {al['p_next_win']:7.1f} {al['p_next_loss']:7.1f} "
            f"{wlr_s:>6} {al['avg_next_pnl']:+8.1f} {aw['p_next_win']:10.1f}"
        )
        lines.append(line)
        print(line, flush=True)
        samples.append({"i": i, "start": s0, "end": s1, "after_loss": al, "after_win": aw})

    p_wins = [s["after_loss"]["p_next_win"] for s in samples if s["after_loss"]["n"] > 0]
    wlrs = [
        s["after_loss"]["win_loss_ratio"]
        for s in samples
        if s["after_loss"]["win_loss_ratio"] is not None
    ]

    def med(xs: list[float]) -> float:
        ys = sorted(xs)
        n = len(ys)
        if not n:
            return 0.0
        if n % 2:
            return ys[n // 2]
        return (ys[n // 2 - 1] + ys[n // 2]) / 2

    n_above_base = sum(1 for p in p_wins if p > base_p)
    lines.extend(
        [
            "",
            "=== 汇总 ===",
            f"近1年: 亏后次日赚钱概率={after_loss_1y['p_next_win']}%  "
            f"盈亏样本比={after_loss_1y['win_loss_ratio']}  "
            f"(无条件={base_p}% / 盈后次日赚={after_win_1y['p_next_win']}%)",
            f"12段: 亏后次日赚%  med={med(p_wins):.1f}  "
            f"min={min(p_wins):.1f}  max={max(p_wins):.1f}  avg={sum(p_wins)/len(p_wins):.1f}",
            f"12段: 盈亏样本比  med={med(wlrs):.2f}  min={min(wlrs):.2f}  max={max(wlrs):.2f}",
            f"12段中亏后次日赚概率 > 近1年无条件({base_p}%): {n_above_base}/{len(p_wins)}",
        ]
    )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "window_1y": {"start": d0, "end": d1},
                "baseline_next_win_pct": base_p,
                "after_loss_1y": after_loss_1y,
                "after_win_1y": after_win_1y,
                "seed": SEED,
                "samples": samples,
                "summary_12": {
                    "p_next_win_med": med(p_wins),
                    "p_next_win_avg": sum(p_wins) / len(p_wins),
                    "wlr_med": med(wlrs),
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines[:12]), flush=True)
    print("\n".join(lines[-8:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
