#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从2022至今随机抽 12 段「连续一年」现网规则收益样本。

规则对齐实盘: BJ00+01 空跌幅 Top3→gate, 5x SL10%, cool past5≥40% 影子,
仓位 equity*0.95/2/n_legs。每段报告: 固定500仓位 与 全复利。
"""
from __future__ import annotations

import json
import random
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import extend_stored_candles, load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT = ROOT / "runs" / "bt_flows" / "random_12_year_samples.json"
TXT = ROOT / "runs" / "bt_flows" / "random_12_year_samples.txt"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
N_SAMPLES = 12
SEED = 20260810
START_FLOOR = datetime(2022, 1, 1, tzinfo=BJ)
YEAR_MS = 365 * 24 * 3600 * 1000


def universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])


def backfill(uni: list[str], target_days: float = 1700.0) -> None:
    print(f"extending {len(uni)} instruments to ~{target_days:.0f}d…", flush=True)
    for i, inst in enumerate(uni, 1):
        t0 = time.time()
        try:
            rows = extend_stored_candles(inst, "1H", target_days=target_days, pause=0.08)
            if rows:
                lo = datetime.fromtimestamp(int(rows[0][0]) / 1000, tz=BJ)
                hi = datetime.fromtimestamp(int(rows[-1][0]) / 1000, tz=BJ)
                print(
                    f"  [{i}/{len(uni)}] {inst}: n={len(rows)} {lo.date()}→{hi.date()} "
                    f"({time.time()-t0:.1f}s)",
                    flush=True,
                )
            else:
                print(f"  [{i}/{len(uni)}] {inst}: empty", flush=True)
        except Exception as e:
            print(f"  [{i}/{len(uni)}] {inst}: FAIL {e}", flush=True)


def load_panel_loose(uni: list[str], min_bars: int = 500) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= min_bars:
            panel[inst] = rows
    return panel


def build_all_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate_window(legs: list[dict], *, t0: int, t1: int, compound: bool, cool: bool) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)
    if not by_ts:
        return {
            "equity_end": EQ0,
            "pnl": 0.0,
            "dd": 0.0,
            "min_eq": EQ0,
            "peak": EQ0,
            "n_tr": 0,
            "n_sk": 0,
            "blew": False,
            "n_days": 0,
        }

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    pnls: list[float] = []
    n_tr = n_sk = 0
    blew = False

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50 and compound:
            break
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
        if cool and past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        base = eq if compound else EQ0
        if not compound and eq < 50:
            # fixed sizing still "trades" on paper bankroll track
            pass
        budget = base * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        pnls.append(pnl)
        n_tr += 1
        if compound:
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
            if eq <= 0:
                blew = True
                eq = 0.0
                break
        else:
            cum = EQ0 + sum(pnls)
            peak = max(peak, cum)
            min_eq = min(min_eq, cum)
            max_dd = max(max_dd, (peak - cum) / peak * 100 if peak else 0)
            eq = cum  # track for reporting

    days = {x["day"] for x in wlegs}
    return {
        "equity_end": round(eq if compound else EQ0 + sum(pnls), 1),
        "pnl": round(sum(pnls), 1),
        "dd": round(max_dd, 1),
        "min_eq": round(min_eq, 1),
        "peak": round(peak, 1),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "blew": blew or (compound and eq < 50 and n_tr > 0 and eq <= 50),
        "n_days": len(days),
        "n_legs": len(wlegs),
    }


def main() -> int:
    uni = universe()
    print(f"universe={len(uni)}", flush=True)
    # ~ from 2022-01: 4.6y
    backfill(uni, target_days=1700)

    print("loading panel…", flush=True)
    panel = load_panel_loose(uni, min_bars=200)
    print(f"panel={len(panel)}", flush=True)
    for inst in list(panel)[:3] + list(panel)[-2:]:
        rows = panel[inst]
        print(
            f"  {inst}: {len(rows)} "
            f"{datetime.fromtimestamp(int(rows[0][0])/1000,tz=BJ).date()}→"
            f"{datetime.fromtimestamp(int(rows[-1][0])/1000,tz=BJ).date()}",
            flush=True,
        )

    print("building legs…", flush=True)
    legs = build_all_legs(panel)
    if not legs:
        print("no legs", flush=True)
        return 1
    days = sorted({x["day"] for x in legs})
    first_ts = min(x["ts"] for x in legs)
    last_ts = max(x["ts"] for x in legs)
    print(
        f"legs={len(legs)} days={len(days)} "
        f"{days[0]}→{days[-1]}",
        flush=True,
    )

    # candidate starts: day timestamps where a full +365d window fits
    floor_ts = max(int(START_FLOOR.timestamp() * 1000), first_ts)
    latest_start = last_ts - YEAR_MS
    if latest_start <= floor_ts:
        print(
            f"不足一年可滑动窗口: floor={datetime.fromtimestamp(floor_ts/1000,tz=BJ)} "
            f"latest_start={datetime.fromtimestamp(latest_start/1000,tz=BJ)}",
            flush=True,
        )
        # still sample what we can: use all starts spaced within available
        span_days = max(1, int((last_ts - first_ts) / 86_400_000) - 365)
        print(f"available span beyond 1y: ~{span_days}d", flush=True)

    # build list of candidate start midnights BJ from floor to latest_start
    candidates: list[int] = []
    cur = datetime.fromtimestamp(floor_ts / 1000, tz=BJ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end_start = datetime.fromtimestamp(max(floor_ts, latest_start) / 1000, tz=BJ)
    if latest_start > floor_ts:
        while cur.timestamp() * 1000 <= latest_start:
            candidates.append(int(cur.timestamp() * 1000))
            cur += timedelta(days=1)
    else:
        # fallback: only one full year ending at last — or shorter note
        candidates = [floor_ts]

    rng = random.Random(SEED)
    if len(candidates) >= N_SAMPLES:
        starts = sorted(rng.sample(candidates, N_SAMPLES))
    else:
        # take all evenly + duplicates warn
        starts = candidates[:]
        while len(starts) < N_SAMPLES and candidates:
            starts.append(rng.choice(candidates))
        starts = sorted(starts)[:N_SAMPLES]

    print(f"candidates={len(candidates)} sampled={len(starts)} seed={SEED}", flush=True)

    rows = []
    lines = [
        f"随机 {N_SAMPLES} 段连续一年样本（seed={SEED}）",
        "规则: 现网 BJ00+01 空跌幅 Top3 gate / 5x / SL10% / cool≥40% 影子 / 权益÷2窗",
        f"本金 {EQ0}U | 腿样本 {days[0]}→{days[-1]} n_days={len(days)} n_legs={len(legs)}",
        f"候选起始日 {len(candidates)} 个（需完整365日历日窗口）",
        "",
        f"{'#':>2} {'start':12s} {'end':12s} {'fix500_pnl':>11} {'fix_dd':>7} "
        f"{'fix_end':>9} {'cmp_pnl':>12} {'cmp_end':>12} {'cmp_dd':>7} "
        f"{'min':>8} {'tr':>4} {'sk':>4} blew",
    ]
    print(lines[-1], flush=True)

    for i, t0 in enumerate(starts, 1):
        t1 = t0 + YEAR_MS
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        fix = simulate_window(legs, t0=t0, t1=t1, compound=False, cool=True)
        cmp_ = simulate_window(legs, t0=t0, t1=t1, compound=True, cool=True)
        row = {
            "i": i,
            "start": d0,
            "end": d1,
            "fixed500": fix,
            "compound": cmp_,
        }
        rows.append(row)
        line = (
            f"{i:2d} {d0:12s} {d1:12s} {fix['pnl']:11.1f} {fix['dd']:7.1f} "
            f"{fix['equity_end']:9.1f} {cmp_['pnl']:12.1f} {cmp_['equity_end']:12.1f} "
            f"{cmp_['dd']:7.1f} {cmp_['min_eq']:8.1f} {fix['n_tr']:4d} {fix['n_sk']:4d} "
            f"{cmp_['blew']}"
        )
        lines.append(line)
        print(line, flush=True)

    fix_pnls = [r["fixed500"]["pnl"] for r in rows]
    cmp_ends = [r["compound"]["equity_end"] for r in rows]
    blew_n = sum(1 for r in rows if r["compound"]["blew"] or r["compound"]["equity_end"] < 100)
    pos_fix = sum(1 for p in fix_pnls if p > 0)

    def stat(xs):
        if not xs:
            return {}
        s = sorted(xs)
        return {
            "mean": round(sum(xs) / len(xs), 1),
            "median": round(s[len(s) // 2], 1),
            "min": round(s[0], 1),
            "max": round(s[-1], 1),
            "p25": round(s[len(s) // 4], 1),
            "p75": round(s[(3 * len(s)) // 4], 1),
        }

    summary = {
        "n": len(rows),
        "seed": SEED,
        "fixed500_pnl": stat(fix_pnls),
        "compound_end": stat(cmp_ends),
        "fixed_green": pos_fix,
        "compound_near_blow": blew_n,
    }
    lines.extend(
        [
            "",
            "=== 汇总（固定500仓位盈亏）===",
            f"  绿样本 {pos_fix}/{len(rows)}",
            f"  均值 {summary['fixed500_pnl'].get('mean')}  中位 {summary['fixed500_pnl'].get('median')}  "
            f"P25 {summary['fixed500_pnl'].get('p25')}  P75 {summary['fixed500_pnl'].get('p75')}",
            f"  最差 {summary['fixed500_pnl'].get('min')}  最好 {summary['fixed500_pnl'].get('max')}",
            "",
            "=== 汇总（全复利期末）===",
            f"  近爆/废号(<100U) {blew_n}/{len(rows)}",
            f"  均值期末 {summary['compound_end'].get('mean')}  中位 {summary['compound_end'].get('median')}",
            f"  最差期末 {summary['compound_end'].get('min')}  最好期末 {summary['compound_end'].get('max')}",
            "",
            "说明: 早期年份宇宙币种较少/上市晚，榜单厚度弱于近年；复利大数仍不可当真。",
        ]
    )

    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps(
            {
                "seed": SEED,
                "n_samples": N_SAMPLES,
                "data_range": [days[0], days[-1]],
                "n_candidates": len(candidates),
                "summary": summary,
                "samples": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines[-18:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
