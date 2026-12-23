#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网实盘最近似 · deny_skip · 随机 12 段连续一年收益。

对齐 live_board_crush / recommend_F_sl10:
  - 全市场 1H 榜 Top3→gate（无 walk-down）
  - deny_skip；cool past5≥40%（跳过仍记影子 SL 进 past5）
  - 5x / SL10% / fee 5bp RT
  - 仓位: H00 → eq*0.95/2；H01 → eq*0.95/1，同日若 H00 已开则不超过当日剩余预算
    （近似实盘 windows_remaining + avail 约束）

已知差距: 无资金费过滤/费率PnL、无滑点/延迟、deny 名单用于早期年有前视偏差。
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
OUT_JSON = ROOT / "runs" / "bt_flows" / "random_12_deny_skip.json"
OUT_TXT = ROOT / "runs" / "bt_flows" / "random_12_deny_skip.txt"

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


def load_deny() -> set[str]:
    p = ROOT / "runs" / "universe_wf_deny.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    return set(raw.get("instruments") or [])


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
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


def _session_budget(base_eq: float, hour: int, day: str, day_used: dict[str, float]) -> float:
    """Match live: H00 ÷2, H01 ÷1, same-day leftover after H00 ≈ avail cap."""
    n_win = 2 if int(hour) == 0 else 1
    budget = max(0.0, float(base_eq) * FRAC) / float(n_win)
    if int(hour) == 1:
        leftover = max(0.0, float(base_eq) * FRAC - float(day_used.get(day) or 0.0))
        budget = min(budget, leftover)
    return budget


def simulate(legs: list[dict], *, t0: int, t1: int, skip: set[str], compound: bool) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)
    if not by_ts:
        return {
            "equity_end": EQ0,
            "pnl": 0.0,
            "ret_pct": 0.0,
            "dd": 0.0,
            "min_eq": EQ0,
            "peak": EQ0,
            "n_tr": 0,
            "n_sk": 0,
            "n_legs": 0,
            "n_names": 0,
            "blew": False,
        }

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    day_used: dict[str, float] = {}
    n_tr = n_sk = 0
    blew = False
    names: set[str] = set()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if compound and eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            names.add(x["inst"])
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        # shadow: always roll past5 (live cool_skip still tracks path SL)
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        n_tr += 1
        base_eq = eq if compound else EQ0
        day = str(grp[0].get("day") or "")
        hour = int(grp[0].get("bj_hour") or 0)
        session_budget = _session_budget(base_eq, hour, day, day_used)
        margin = session_budget / max(len(grp), 1)
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + session_budget
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        # Fixed sizing keeps trading at EQ0 even if paper bankroll dips; only compound blows
        if compound and eq <= 0:
            blew = True
            eq = 0.0
            break

    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "n_names": len(names),
        "blew": blew,
    }


def fmt(r: dict) -> str:
    return (
        f"end={r['equity_end']:>14.2f} pnl={r['pnl']:>+14.2f} "
        f"ret={r['ret_pct']:>+10.1f}% DD={r['dd']:6.2f}% min={r['min_eq']:10.2f} "
        f"tr={r['n_tr']:3d} sk={r['n_sk']:3d} legs={r['n_legs']:4d} blew={r['blew']}"
    )


def main() -> int:
    deny = load_deny()
    now = datetime.now(BJ)
    t_end = int(now.timestamp() * 1000)

    print(f"deny n={len(deny)} seed={SEED} eq0={EQ0}", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs_all = build_legs(panel)
    # apply deny once for sampling span
    legs = [x for x in legs_all if x["inst"] not in deny]
    print(f"legs_all={len(legs_all)} after_deny={len(legs)}", flush=True)
    if len(legs) < 200:
        print("too few legs", flush=True)
        return 2

    ts_list = sorted({x["ts"] for x in legs})
    data_lo = ts_list[0]
    data_hi = ts_list[-1]
    # last start so that start+1y <= min(now, data_hi+1d)
    hi_cap = min(t_end, data_hi + 24 * 3600 * 1000)
    latest_start = hi_cap - YEAR_MS
    if latest_start <= data_lo:
        print("history too short for 1y windows", flush=True)
        return 2

    rng = random.Random(SEED)
    # sample distinct-ish starts (at least 30d apart)
    candidates = []
    tries = 0
    while len(candidates) < N_SAMPLES * 8 and tries < 5000:
        tries += 1
        t0 = rng.randint(data_lo, latest_start)
        t1 = t0 + YEAR_MS
        n = sum(1 for x in legs if t0 <= x["ts"] < t1)
        if n < MIN_LEGS_YEAR:
            continue
        if any(abs(t0 - c) < 30 * 24 * 3600 * 1000 for c in candidates):
            continue
        candidates.append(t0)
    rng.shuffle(candidates)
    starts = sorted(candidates[:N_SAMPLES])
    if len(starts) < N_SAMPLES:
        # relax spacing
        starts = []
        while len(starts) < N_SAMPLES and tries < 8000:
            tries += 1
            t0 = rng.randint(data_lo, latest_start)
            t1 = t0 + YEAR_MS
            n = sum(1 for x in legs if t0 <= x["ts"] < t1)
            if n < MIN_LEGS_YEAR:
                continue
            starts.append(t0)
        starts = sorted(starts[:N_SAMPLES])

    lines = [
        "现网实盘最近似 · deny_skip · 随机12段连续一年",
        f"eq0={EQ0} 5x SL10% cool≥40%影子 BJ00+01 Top3→gate",
        "仓位: H00=eq*0.95/2  H01=eq*0.95/1(同日剩余预算)  deny_skip  fixed+compound",
        f"deny n={len(deny)} panel={len(panel)} legs_after_deny={len(legs)} seed={SEED}",
        f"data_span {datetime.fromtimestamp(data_lo/1000,tz=BJ).date()} → "
        f"{datetime.fromtimestamp(data_hi/1000,tz=BJ).date()}",
        "NOTE: deny 名单来自近期 WF，用于更早年份有前视/制度偏差；无资金费过滤",
        "",
    ]
    samples = []
    for i, t0 in enumerate(starts, 1):
        t1 = t0 + YEAR_MS
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        fix = simulate(legs_all, t0=t0, t1=t1, skip=deny, compound=False)
        comp = simulate(legs_all, t0=t0, t1=t1, skip=deny, compound=True)
        row = {
            "i": i,
            "start": d0,
            "end": d1,
            "fixed": fix,
            "compound": comp,
        }
        samples.append(row)
        lines.append(f"=== [{i:02d}] {d0} → {d1} ===")
        lines.append(f"  fixed    {fmt(fix)}")
        lines.append(f"  compound {fmt(comp)}")
        lines.append("")
        print(f"[{i:02d}] {d0}→{d1} C pnl={comp['pnl']:+.2f} DD={comp['dd']}% blew={comp['blew']}", flush=True)

    # summary stats on compound
    cp = [s["compound"]["pnl"] for s in samples]
    cr = [s["compound"]["ret_pct"] for s in samples]
    cd = [s["compound"]["dd"] for s in samples]
    n_blew = sum(1 for s in samples if s["compound"]["blew"])
    n_pos = sum(1 for x in cp if x > 0)

    def med(xs):
        ys = sorted(xs)
        n = len(ys)
        if not n:
            return 0.0
        if n % 2:
            return ys[n // 2]
        return (ys[n // 2 - 1] + ys[n // 2]) / 2

    lines += [
        "=== 复利汇总 ===",
        f"n={len(samples)} win_years={n_pos}/{len(samples)} blew={n_blew}",
        f"pnl  min={min(cp):+.2f} med={med(cp):+.2f} max={max(cp):+.2f} avg={sum(cp)/len(cp):+.2f}",
        f"ret% min={min(cr):+.1f} med={med(cr):+.1f} max={max(cr):+.1f} avg={sum(cr)/len(cr):+.1f}",
        f"DD%  min={min(cd):.1f} med={med(cd):.1f} max={max(cd):.1f} avg={sum(cd)/len(cd):.1f}",
        "",
        "=== 固定本金汇总 ===",
    ]
    fp = [s["fixed"]["pnl"] for s in samples]
    fr = [s["fixed"]["ret_pct"] for s in samples]
    fd = [s["fixed"]["dd"] for s in samples]
    lines += [
        f"pnl  min={min(fp):+.2f} med={med(fp):+.2f} max={max(fp):+.2f} avg={sum(fp)/len(fp):+.2f}",
        f"ret% min={min(fr):+.1f} med={med(fr):+.1f} max={max(fr):+.1f} avg={sum(fr)/len(fr):+.1f}",
        f"DD%  min={min(fd):.1f} med={med(fd):.1f} max={max(fd):.1f} avg={sum(fd)/len(fd):.1f}",
    ]

    report = {
        "eq0": EQ0,
        "seed": SEED,
        "n": len(samples),
        "deny_n": len(deny),
        "rules": "live-closest deny_skip Top3→gate cool shadow H00÷2 H01÷1 leftover",
        "samples": samples,
        "summary_compound": {
            "win_years": n_pos,
            "blew": n_blew,
            "pnl_min": min(cp),
            "pnl_med": med(cp),
            "pnl_max": max(cp),
            "pnl_avg": sum(cp) / len(cp),
            "ret_med": med(cr),
            "dd_med": med(cd),
        },
        "summary_fixed": {
            "pnl_min": min(fp),
            "pnl_med": med(fp),
            "pnl_max": max(fp),
            "pnl_avg": sum(fp) / len(fp),
            "ret_med": med(fr),
            "dd_med": med(fd),
        },
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[-20:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
