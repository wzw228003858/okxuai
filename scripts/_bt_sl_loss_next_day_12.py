#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随机12段一年 · 止损/亏损 次日规律（现网最近似固定500）。

口径:
  - 有交易的北京日历日序列（中间纯冷却日跳过）
  - 日止损: 当日任一成交腿路径触及 SL10%
  - 日亏损: 当日合计 pnl < 0
  - 条件概率相对「无条件次日」对比是否有粘性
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
OUT_TXT = ROOT / "runs" / "bt_flows" / "sl_loss_next_day_12.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "sl_loss_next_day_12.json"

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


def daily_series(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> list[dict]:
    """Sorted traded days: pnl, n_sl_legs, n_legs, has_sl, is_loss."""
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    recent: list[float] = []
    day_used: dict[str, float] = {}
    by_day: dict[str, dict] = defaultdict(lambda: {"pnl": 0.0, "n_sl": 0, "n_legs": 0})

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
        row = by_day[day]
        row["pnl"] += pnl
        row["n_sl"] += n_sl
        row["n_legs"] += len(grp)

    out = []
    for day in sorted(by_day):
        r = by_day[day]
        out.append(
            {
                "day": day,
                "pnl": round(r["pnl"], 4),
                "n_sl": int(r["n_sl"]),
                "n_legs": int(r["n_legs"]),
                "has_sl": r["n_sl"] > 0,
                "is_loss": r["pnl"] < 0,
                "sl_frac": round(r["n_sl"] / r["n_legs"], 3) if r["n_legs"] else 0.0,
            }
        )
    return out


def cond_prob(series: list[dict], *, cond_key: str, next_key: str) -> dict:
    """P(next_key | cond_key) on consecutive traded days."""
    n = n_true = 0
    for i in range(len(series) - 1):
        if not series[i][cond_key]:
            continue
        n += 1
        if series[i + 1][next_key]:
            n_true += 1
    return {
        "n": n,
        "n_true": n_true,
        "pct": round(100.0 * n_true / n, 1) if n else 0.0,
    }


def base_rate(series: list[dict], key: str) -> dict:
    """Unconditional rate of key on days that have a predecessor (i.e. as 'next' day)."""
    if len(series) < 2:
        return {"n": 0, "n_true": 0, "pct": 0.0}
    xs = series[1:]
    n = len(xs)
    n_true = sum(1 for x in xs if x[key])
    return {"n": n, "n_true": n_true, "pct": round(100.0 * n_true / n, 1) if n else 0.0}


def analyze(series: list[dict]) -> dict:
    return {
        "n_trade_days": len(series),
        "base_next_sl": base_rate(series, "has_sl"),
        "base_next_loss": base_rate(series, "is_loss"),
        "sl_then_sl": cond_prob(series, cond_key="has_sl", next_key="has_sl"),
        "sl_then_loss": cond_prob(series, cond_key="has_sl", next_key="is_loss"),
        "no_sl_then_sl": _inv_cond(series, "has_sl", "has_sl"),
        "loss_then_loss": cond_prob(series, cond_key="is_loss", next_key="is_loss"),
        "loss_then_sl": cond_prob(series, cond_key="is_loss", next_key="has_sl"),
        "win_then_loss": _inv_cond(series, "is_loss", "is_loss"),
        "win_then_sl": _inv_cond(series, "is_loss", "has_sl"),
    }


def _inv_cond(series: list[dict], cond_key: str, next_key: str) -> dict:
    """P(next_key | NOT cond_key)."""
    n = n_true = 0
    for i in range(len(series) - 1):
        if series[i][cond_key]:
            continue
        n += 1
        if series[i + 1][next_key]:
            n_true += 1
    return {
        "n": n,
        "n_true": n_true,
        "pct": round(100.0 * n_true / n, 1) if n else 0.0,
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

    # recent 1y
    t0_1y = int((now - timedelta(days=DAYS_1Y)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0_1y / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")
    s1y = daily_series(legs_all, t0=t0_1y, t1=t_end, skip=deny)
    a1y = analyze(s1y)

    # random 12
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

    samples = []
    lines = [
        "止损/亏损 次日规律 · 现网最近似固定500 · seed=20260815",
        "「日止损」=当日任一成交腿触及 SL10%；「日亏损」=当日合计pnl<0",
        "「次日」=下一有交易的北京日历日",
        "",
        f"=== 近1年 {d0} → {d1} ===",
        f"有交易日={a1y['n_trade_days']}",
        f"无条件次日有止损: {a1y['base_next_sl']['pct']}%  (n={a1y['base_next_sl']['n']})",
        f"无条件次日亏损:   {a1y['base_next_loss']['pct']}%  (n={a1y['base_next_loss']['n']})",
        f"今日有止损 → 次日有止损: {a1y['sl_then_sl']['pct']}%  "
        f"({a1y['sl_then_sl']['n_true']}/{a1y['sl_then_sl']['n']})",
        f"今日无止损 → 次日有止损: {a1y['no_sl_then_sl']['pct']}%  "
        f"({a1y['no_sl_then_sl']['n_true']}/{a1y['no_sl_then_sl']['n']})",
        f"今日有止损 → 次日亏损:   {a1y['sl_then_loss']['pct']}%  "
        f"({a1y['sl_then_loss']['n_true']}/{a1y['sl_then_loss']['n']})",
        f"今日亏损 → 次日亏损:     {a1y['loss_then_loss']['pct']}%  "
        f"({a1y['loss_then_loss']['n_true']}/{a1y['loss_then_loss']['n']})",
        f"今日盈利 → 次日亏损:     {a1y['win_then_loss']['pct']}%  "
        f"({a1y['win_then_loss']['n_true']}/{a1y['win_then_loss']['n']})",
        f"今日亏损 → 次日有止损:   {a1y['loss_then_sl']['pct']}%  "
        f"({a1y['loss_then_sl']['n_true']}/{a1y['loss_then_sl']['n']})",
        f"今日盈利 → 次日有止损:   {a1y['win_then_sl']['pct']}%  "
        f"({a1y['win_then_sl']['n_true']}/{a1y['win_then_sl']['n']})",
        "",
        f"=== 随机{N_SAMPLES}段一年 ===",
        f"{'#':>2} {'start':10s} {'end':10s} {'基SL%':>6} {'SL→SL%':>7} {'无SL→SL%':>8} "
        f"{'ΔSL':>6} {'基亏%':>6} {'亏→亏%':>7} {'盈→亏%':>7} {'Δ亏':>6}",
    ]

    for i, t0s in enumerate(starts, 1):
        t1s = t0s + YEAR_MS
        s0 = datetime.fromtimestamp(t0s / 1000, tz=BJ).strftime("%Y-%m-%d")
        s1 = datetime.fromtimestamp(t1s / 1000, tz=BJ).strftime("%Y-%m-%d")
        series = daily_series(legs_all, t0=t0s, t1=t1s, skip=deny)
        a = analyze(series)
        d_sl = round(a["sl_then_sl"]["pct"] - a["base_next_sl"]["pct"], 1)
        d_loss = round(a["loss_then_loss"]["pct"] - a["base_next_loss"]["pct"], 1)
        line = (
            f"{i:2d} {s0} {s1} {a['base_next_sl']['pct']:6.1f} {a['sl_then_sl']['pct']:7.1f} "
            f"{a['no_sl_then_sl']['pct']:8.1f} {d_sl:+6.1f} {a['base_next_loss']['pct']:6.1f} "
            f"{a['loss_then_loss']['pct']:7.1f} {a['win_then_loss']['pct']:7.1f} {d_loss:+6.1f}"
        )
        lines.append(line)
        print(line, flush=True)
        samples.append({"i": i, "start": s0, "end": s1, **a, "delta_sl": d_sl, "delta_loss": d_loss})

    sl_then = [s["sl_then_sl"]["pct"] for s in samples]
    base_sl = [s["base_next_sl"]["pct"] for s in samples]
    no_sl = [s["no_sl_then_sl"]["pct"] for s in samples]
    loss_then = [s["loss_then_loss"]["pct"] for s in samples]
    base_loss = [s["base_next_loss"]["pct"] for s in samples]
    win_then_loss = [s["win_then_loss"]["pct"] for s in samples]
    d_sls = [s["delta_sl"] for s in samples]
    d_losses = [s["delta_loss"] for s in samples]

    lines.extend(
        [
            "",
            "=== 12段汇总 ===",
            f"今日有止损→次日有止损  med={med(sl_then):.1f}%  "
            f"avg={sum(sl_then)/len(sl_then):.1f}%  "
            f"范围 {min(sl_then):.1f}~{max(sl_then):.1f}",
            f"无条件次日有止损      med={med(base_sl):.1f}%  "
            f"avg={sum(base_sl)/len(base_sl):.1f}%",
            f"今日无止损→次日有止损  med={med(no_sl):.1f}%",
            f"相对无条件 Δ(SL→SL)   med={med(d_sls):+.1f}  "
            f"avg={sum(d_sls)/len(d_sls):+.1f}  "
            f"(正=止损有粘性)",
            "",
            f"今日亏损→次日亏损    med={med(loss_then):.1f}%  "
            f"avg={sum(loss_then)/len(loss_then):.1f}%  "
            f"范围 {min(loss_then):.1f}~{max(loss_then):.1f}",
            f"无条件次日亏损        med={med(base_loss):.1f}%",
            f"今日盈利→次日亏损    med={med(win_then_loss):.1f}%",
            f"相对无条件 Δ(亏→亏)   med={med(d_losses):+.1f}  "
            f"avg={sum(d_losses)/len(d_losses):+.1f}",
            "",
            "读法: Δ≈0 表示没有明显「今天打止损明天更容易再打」的规律；",
            "      亏→亏 若明显高于 盈→亏 / 无条件，才算亏损粘性。",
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
                    "sl_then_sl_med": med(sl_then),
                    "sl_then_sl_avg": sum(sl_then) / len(sl_then),
                    "base_sl_med": med(base_sl),
                    "no_sl_then_sl_med": med(no_sl),
                    "delta_sl_med": med(d_sls),
                    "loss_then_loss_med": med(loss_then),
                    "loss_then_loss_avg": sum(loss_then) / len(loss_then),
                    "base_loss_med": med(base_loss),
                    "win_then_loss_med": med(win_then_loss),
                    "delta_loss_med": med(d_losses),
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines[:20]), flush=True)
    print("\n".join(lines[-14:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
