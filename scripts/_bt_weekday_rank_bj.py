#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""周一～周日赚钱排名 · 近1年 + 随机12段一年（现网最近似固定500）。"""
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
OUT_TXT = ROOT / "runs" / "bt_flows" / "weekday_rank_bj.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "weekday_rank_bj.json"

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
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WD_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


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


def weekday_stats(legs: list[dict], *, t0: int, t1: int, skip: set[str]) -> dict[str, dict]:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    recent: list[float] = []
    day_used: dict[str, float] = {}
    # wd -> accumulators
    acc = {
        i: {"pnl": 0.0, "n_tr": 0, "n_sk": 0, "wins": 0, "day_pnl": defaultdict(float)}
        for i in range(7)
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
        if past5 is not None and past5 >= COOL:
            acc[wd]["n_sk"] += 1
            continue
        budget = session_budget(EQ0, hour, day, day_used)
        margin = budget / max(len(grp), 1)
        notional = margin * LEVER
        pnl = sum(notional * r - notional * FEE * 2 for r in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + budget
        a = acc[wd]
        a["pnl"] += pnl
        a["n_tr"] += 1
        a["wins"] += int(pnl > 0)
        a["day_pnl"][day] += pnl

    out = {}
    for i in range(7):
        a = acc[i]
        n = a["n_tr"]
        days = a["day_pnl"]
        nd = len(days)
        green = sum(1 for p in days.values() if p > 0)
        out[WD[i]] = {
            "cn": WD_CN[i],
            "pnl": round(a["pnl"], 2),
            "n_tr": n,
            "n_sk": a["n_sk"],
            "n_days": nd,
            "avg_sess": round(a["pnl"] / n, 2) if n else 0.0,
            "avg_day": round(a["pnl"] / nd, 2) if nd else 0.0,
            "win_pct": round(100.0 * a["wins"] / n, 1) if n else 0.0,
            "green_days": green,
            "red_days": nd - green,
        }
    return out


def rank_by_avg_day(stats: dict[str, dict]) -> list[dict]:
    rows = [{"wd": k, **v} for k, v in stats.items()]
    rows.sort(key=lambda x: (-x["avg_day"], -x["avg_sess"], -x["pnl"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def main() -> int:
    deny = load_deny()
    now = datetime.now(BJ)
    t_end = int(now.timestamp() * 1000)

    print(f"deny={len(deny)} seed={SEED}", flush=True)
    panel = load_panel(all_universe())
    legs_all = build_legs(panel)
    legs = [x for x in legs_all if x["inst"] not in deny]
    print(f"panel={len(panel)} legs_after_deny={len(legs)}", flush=True)

    # 1y
    t0_1y = int((now - timedelta(days=DAYS_1Y)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0_1y / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")
    stats_1y = weekday_stats(legs_all, t0=t0_1y, t1=t_end, skip=deny)
    rank_1y = rank_by_avg_day(stats_1y)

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

    # per-sample avg_day; aggregate mean/median and top1 counts
    per_sample_avg_day: dict[str, list[float]] = {w: [] for w in WD}
    top1_count = {w: 0 for w in WD}
    sample_ranks = []

    for i, t0s in enumerate(starts, 1):
        t1s = t0s + YEAR_MS
        st = weekday_stats(legs_all, t0=t0s, t1=t1s, skip=deny)
        rk = rank_by_avg_day(st)
        top1_count[rk[0]["wd"]] += 1
        for w in WD:
            per_sample_avg_day[w].append(st[w]["avg_day"])
        sample_ranks.append(
            {
                "i": i,
                "start": datetime.fromtimestamp(t0s / 1000, tz=BJ).strftime("%Y-%m-%d"),
                "end": datetime.fromtimestamp(t1s / 1000, tz=BJ).strftime("%Y-%m-%d"),
                "rank_order": [r["wd"] for r in rk],
                "avg_day": {w: st[w]["avg_day"] for w in WD},
            }
        )
        print(
            f"[{i:02d}] top1={rk[0]['cn']}({rk[0]['avg_day']:+.1f}) "
            f"bottom={rk[-1]['cn']}({rk[-1]['avg_day']:+.1f})",
            flush=True,
        )

    def med(xs: list[float]) -> float:
        ys = sorted(xs)
        n = len(ys)
        if not n:
            return 0.0
        if n % 2:
            return ys[n // 2]
        return (ys[n // 2 - 1] + ys[n // 2]) / 2

    agg = {}
    for w in WD:
        xs = per_sample_avg_day[w]
        agg[w] = {
            "cn": WD_CN[WD.index(w)],
            "avg_day_mean": round(sum(xs) / len(xs), 2),
            "avg_day_med": round(med(xs), 2),
            "avg_day_min": round(min(xs), 2),
            "avg_day_max": round(max(xs), 2),
            "top1_n": top1_count[w],
        }
    rank_12 = sorted(agg.values(), key=lambda x: (-x["avg_day_med"], -x["avg_day_mean"]))
    for i, r in enumerate(rank_12, 1):
        r["rank"] = i
        # attach wd key
        for w in WD:
            if WD_CN[WD.index(w)] == r["cn"]:
                r["wd"] = w
                break

    lines = [
        "北京时间 周一～周日赚钱排名 · 现网最近似固定500",
        "排名主口径: 有交易日均 pnl（可比）；附会话均/合计/胜率",
        "",
        f"=== 近1年 {d0} → {d1}（按日均排名）===",
        f"{'名次':>4} {'星期':4s} {'日均pnl':>9} {'会话均':>9} {'合计pnl':>10} "
        f"{'胜率%':>7} {'交易日':>6} {'绿/红':>7}",
    ]
    for r in rank_1y:
        lines.append(
            f"{r['rank']:>4d} {r['cn']:4s} {r['avg_day']:>+9.1f} {r['avg_sess']:>+9.1f} "
            f"{r['pnl']:>+10.1f} {r['win_pct']:>7.1f} {r['n_days']:>6d} "
            f"{r['green_days']}/{r['red_days']}"
        )

    lines.extend(
        [
            "",
            f"=== 随机{N_SAMPLES}段一年汇总 (seed={SEED}，按日均中位排名) ===",
            f"{'名次':>4} {'星期':4s} {'日均中位':>9} {'日均均值':>9} {'最差年':>9} {'最好年':>9} {'Top1次数':>8}",
        ]
    )
    for r in rank_12:
        lines.append(
            f"{r['rank']:>4d} {r['cn']:4s} {r['avg_day_med']:>+9.1f} {r['avg_day_mean']:>+9.1f} "
            f"{r['avg_day_min']:>+9.1f} {r['avg_day_max']:>+9.1f} {r['top1_n']:>8d}"
        )

    # consensus: average of 1y rank and 12-rank
    r1 = {r["wd"]: r["rank"] for r in rank_1y}
    r12 = {r["wd"]: r["rank"] for r in rank_12}
    consensus = sorted(
        WD,
        key=lambda w: (r1[w] + r12[w], r1[w], -stats_1y[w]["avg_day"]),
    )
    lines.extend(
        [
            "",
            "=== 综合排名（近1年名次 + 12段中位名次，越小越好）===",
        ]
    )
    for i, w in enumerate(consensus, 1):
        lines.append(
            f"{i}. {WD_CN[WD.index(w)]}  "
            f"(近1年#{r1[w]} 日均{stats_1y[w]['avg_day']:+.1f} / "
            f"12段#{r12[w]} 中位{agg[w]['avg_day_med']:+.1f})"
        )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "window_1y": {"start": d0, "end": d1},
                "rank_1y": rank_1y,
                "rank_12_med": rank_12,
                "consensus": [
                    {
                        "rank": i,
                        "wd": w,
                        "cn": WD_CN[WD.index(w)],
                        "rank_1y": r1[w],
                        "rank_12": r12[w],
                    }
                    for i, w in enumerate(consensus, 1)
                ],
                "samples": sample_ranks,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
