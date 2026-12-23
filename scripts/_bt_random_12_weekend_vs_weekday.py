#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随机12段连续一年 · 北京时间周末 vs 工作日（现网最近似固定仓位）。"""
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
OUT_TXT = ROOT / "runs" / "bt_flows" / "random_12_weekend_vs_weekday.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "random_12_weekend_vs_weekday.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
COOL = 0.40
N_SAMPLES = 12
SEED = 20260815  # same as random_12_deny_skip
YEAR_MS = 365 * 24 * 3600 * 1000
MIN_BARS = 200
MIN_LEGS_YEAR = 80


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


def analyze_window(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    recent: list[float] = []
    day_used: dict[str, float] = {}
    buckets = {
        "weekend": {"pnl": 0.0, "n_tr": 0, "n_sk": 0, "wins": 0, "days": set()},
        "weekday": {"pnl": 0.0, "n_tr": 0, "n_sk": 0, "wins": 0, "days": set()},
        "Sat": {"pnl": 0.0, "n_tr": 0, "n_sk": 0, "wins": 0, "days": set()},
        "Sun": {"pnl": 0.0, "n_tr": 0, "n_sk": 0, "wins": 0, "days": set()},
    }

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
        wd = datetime.strptime(day, "%Y-%m-%d").weekday()
        is_we = wd >= 5
        key = "weekend" if is_we else "weekday"
        sat_sun = "Sat" if wd == 5 else ("Sun" if wd == 6 else None)

        if past5 is not None and past5 >= COOL:
            buckets[key]["n_sk"] += 1
            if sat_sun:
                buckets[sat_sun]["n_sk"] += 1
            continue

        budget = session_budget(EQ0, hour, day, day_used)
        margin = budget / max(len(grp), 1)
        notional = margin * LEVER
        pnl = sum(notional * r - notional * FEE * 2 for r in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + budget

        for k in (key, sat_sun) if sat_sun else (key,):
            b = buckets[k]
            b["pnl"] += pnl
            b["n_tr"] += 1
            b["wins"] += int(pnl > 0)
            b["days"].add(day)

    def pack(b: dict) -> dict:
        n = int(b["n_tr"])
        nd = len(b["days"])
        return {
            "pnl": round(b["pnl"], 2),
            "n_tr": n,
            "n_sk": int(b["n_sk"]),
            "n_days": nd,
            "avg_sess": round(b["pnl"] / n, 2) if n else 0.0,
            "avg_day": round(b["pnl"] / nd, 2) if nd else 0.0,
            "win_pct": round(100.0 * b["wins"] / n, 1) if n else 0.0,
        }

    we = pack(buckets["weekend"])
    wd_ = pack(buckets["weekday"])
    sat = pack(buckets["Sat"])
    sun = pack(buckets["Sun"])
    # edge: weekend weaker if avg_day and avg_sess both lower
    if we["avg_day"] < wd_["avg_day"] and we["avg_sess"] < wd_["avg_sess"]:
        edge = "weekend_weaker"
    elif we["avg_day"] > wd_["avg_day"] and we["avg_sess"] > wd_["avg_sess"]:
        edge = "weekend_stronger"
    elif we["avg_day"] < wd_["avg_day"]:
        edge = "weekend_day_weaker"
    elif we["avg_day"] > wd_["avg_day"]:
        edge = "weekend_day_stronger"
    else:
        edge = "similar"

    return {
        "weekend": we,
        "weekday": wd_,
        "Sat": sat,
        "Sun": sun,
        "edge": edge,
        "delta_avg_day": round(we["avg_day"] - wd_["avg_day"], 2),
        "delta_avg_sess": round(we["avg_sess"] - wd_["avg_sess"], 2),
    }


def main() -> int:
    deny = load_deny()
    now = datetime.now(BJ)
    t_end = int(now.timestamp() * 1000)

    print(f"deny n={len(deny)} seed={SEED}", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs_all = build_legs(panel)
    legs = [x for x in legs_all if x["inst"] not in deny]
    print(f"legs_all={len(legs_all)} after_deny={len(legs)}", flush=True)

    ts_list = sorted({x["ts"] for x in legs})
    data_lo, data_hi = ts_list[0], ts_list[-1]
    hi_cap = min(t_end, data_hi + 24 * 3600 * 1000)
    latest_start = hi_cap - YEAR_MS
    if latest_start <= data_lo:
        print("history too short", flush=True)
        return 2

    rng = random.Random(SEED)
    candidates = []
    tries = 0
    while len(candidates) < N_SAMPLES * 8 and tries < 5000:
        tries += 1
        t0 = rng.randint(data_lo, latest_start)
        n = sum(1 for x in legs if t0 <= x["ts"] < t0 + YEAR_MS)
        if n < MIN_LEGS_YEAR:
            continue
        if any(abs(t0 - c) < 30 * 24 * 3600 * 1000 for c in candidates):
            continue
        candidates.append(t0)
    rng.shuffle(candidates)
    starts = sorted(candidates[:N_SAMPLES])
    if len(starts) < N_SAMPLES:
        starts = []
        while len(starts) < N_SAMPLES and tries < 8000:
            tries += 1
            t0 = rng.randint(data_lo, latest_start)
            n = sum(1 for x in legs if t0 <= x["ts"] < t0 + YEAR_MS)
            if n < MIN_LEGS_YEAR:
                continue
            starts.append(t0)
        starts = sorted(starts[:N_SAMPLES])

    lines = [
        "随机12段一年 · BJ周末 vs 工作日（现网最近似 · 固定500）",
        f"seed={SEED} Top3→gate deny cool≥40%影子 5x SL10% H00÷2 H01÷1",
        f"data {datetime.fromtimestamp(data_lo/1000,tz=BJ).date()} → "
        f"{datetime.fromtimestamp(data_hi/1000,tz=BJ).date()}",
        "",
        f"{'#':>2} {'start':10s} {'end':10s} {'we_pnl':>9} {'wd_pnl':>9} "
        f"{'we_day':>8} {'wd_day':>8} {'Δ日均':>8} {'we_sess':>8} {'wd_sess':>8} "
        f"{'Sat日均':>8} {'Sun日均':>8} edge",
    ]

    samples = []
    for i, t0 in enumerate(starts, 1):
        t1 = t0 + YEAR_MS
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        a = analyze_window(legs_all, t0=t0, t1=t1, skip=deny)
        row = {"i": i, "start": d0, "end": d1, **a}
        samples.append(row)
        line = (
            f"{i:2d} {d0} {d1} {a['weekend']['pnl']:+9.1f} {a['weekday']['pnl']:+9.1f} "
            f"{a['weekend']['avg_day']:+8.1f} {a['weekday']['avg_day']:+8.1f} "
            f"{a['delta_avg_day']:+8.1f} {a['weekend']['avg_sess']:+8.1f} "
            f"{a['weekday']['avg_sess']:+8.1f} {a['Sat']['avg_day']:+8.1f} "
            f"{a['Sun']['avg_day']:+8.1f} {a['edge']}"
        )
        lines.append(line)
        print(line, flush=True)

    n_weaker = sum(1 for s in samples if "weaker" in s["edge"])
    n_stronger = sum(1 for s in samples if "stronger" in s["edge"])
    n_sun_worse_sat = sum(1 for s in samples if s["Sun"]["avg_day"] < s["Sat"]["avg_day"])
    deltas_day = [s["delta_avg_day"] for s in samples]
    deltas_sess = [s["delta_avg_sess"] for s in samples]
    we_pnls = [s["weekend"]["pnl"] for s in samples]
    wd_pnls = [s["weekday"]["pnl"] for s in samples]

    def med(xs: list[float]) -> float:
        ys = sorted(xs)
        n = len(ys)
        if not n:
            return 0.0
        if n % 2:
            return ys[n // 2]
        return (ys[n // 2 - 1] + ys[n // 2]) / 2

    lines.extend(
        [
            "",
            "=== 汇总 ===",
            f"周末更弱样本 {n_weaker}/{len(samples)}  周末更强 {n_stronger}/{len(samples)}",
            f"周日日均 < 周六日均: {n_sun_worse_sat}/{len(samples)}",
            f"Δ日均(周末-工作日)  med={med(deltas_day):+.1f}  "
            f"min={min(deltas_day):+.1f}  max={max(deltas_day):+.1f}  "
            f"avg={sum(deltas_day)/len(deltas_day):+.1f}",
            f"Δ会话均(周末-工作日) med={med(deltas_sess):+.1f}  "
            f"min={min(deltas_sess):+.1f}  max={max(deltas_sess):+.1f}",
            f"周末总pnl med={med(we_pnls):+.1f}  工作日总pnl med={med(wd_pnls):+.1f}",
            "",
            "结论口径: 固定500会话盈亏；Δ日均<0 表示该年周末日均弱于工作日。",
        ]
    )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "seed": SEED,
                "n": len(samples),
                "summary": {
                    "weekend_weaker_n": n_weaker,
                    "weekend_stronger_n": n_stronger,
                    "sun_worse_than_sat_n": n_sun_worse_sat,
                    "delta_avg_day_med": med(deltas_day),
                    "delta_avg_day_avg": sum(deltas_day) / len(deltas_day),
                    "delta_avg_sess_med": med(deltas_sess),
                },
                "samples": samples,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines[-12:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
