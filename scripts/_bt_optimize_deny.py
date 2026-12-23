#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""优化 deny：多窗口提炼 + 在固定12段一年样本上择优。"""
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
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_JSON = OUT_DIR / "optimize_deny.json"
OUT_TXT = OUT_DIR / "optimize_deny.txt"
DENY_JSON = ROOT / "runs" / "universe_wf_deny.json"
ALLOW_JSON = ROOT / "runs" / "universe_wf_allow.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
MIN_N = 5
DENY_SL = 0.45
SEED = 20260811
YEAR_MS = 365 * 24 * 3600 * 1000
N_SAMPLES = 12


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def all_universe() -> list[str]:
    items = json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8"))[
        "instruments"
    ]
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


def coin_stats(legs: list[dict], t0: int, t1: int) -> dict[str, dict]:
    margin = EQ0 * FRAC / N_WIN / 3
    notional = margin * LEVER
    by: dict[str, dict] = {}
    for x in legs:
        if not (t0 <= x["ts"] < t1):
            continue
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        pnl = notional * ret - notional * FEE * 2
        inst = x["inst"]
        row = by.get(inst)
        if row is None:
            row = {
                "inst": inst,
                "base": inst.split("-")[0],
                "n": 0,
                "n_sl": 0,
                "n_win": 0,
                "sum_ret": 0.0,
                "pnl": 0.0,
            }
            by[inst] = row
        row["n"] += 1
        row["sum_ret"] += ret
        row["pnl"] += pnl
        row["n_sl"] += int(reason == "sl")
        row["n_win"] += int(pnl > 0)
    for r in by.values():
        n = r["n"]
        r["avg_ret"] = r["sum_ret"] / n if n else 0.0
        r["sl_rate"] = r["n_sl"] / n if n else 0.0
        r["win_pct"] = r["n_win"] / n * 100 if n else 0.0
        del r["sum_ret"]
    return by


def pick_deny(stats: dict[str, dict], *, sl_ge: float = DENY_SL, min_n: int = MIN_N) -> set[str]:
    out = set()
    for inst, r in stats.items():
        if r["n"] < min_n:
            continue
        if r["avg_ret"] < 0 or r["sl_rate"] >= sl_ge:
            out.add(inst)
    return out


def simulate(legs: list[dict], *, t0: int, t1: int, skip: set[str], compound: bool) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)
    if not by_ts:
        return {
            "pnl": 0.0,
            "ret_pct": 0.0,
            "dd": 0.0,
            "min_eq": EQ0,
            "equity_end": EQ0,
            "n_tr": 0,
            "blew": False,
        }
    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    n_tr = 0
    blew = False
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
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            continue
        n_tr += 1
        base_eq = eq if compound else EQ0
        margin = base_eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    return {
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "equity_end": round(eq, 2),
        "n_tr": n_tr,
        "blew": blew,
    }


def med(xs: list[float]) -> float:
    ys = sorted(xs)
    n = len(ys)
    if not n:
        return 0.0
    if n % 2:
        return ys[n // 2]
    return (ys[n // 2 - 1] + ys[n // 2]) / 2


def score_deny(legs: list[dict], deny: set[str], windows: list[tuple[int, int]]) -> dict:
    fixes = []
    comps = []
    blew = 0
    for t0, t1 in windows:
        f = simulate(legs, t0=t0, t1=t1, skip=deny, compound=False)
        c = simulate(legs, t0=t0, t1=t1, skip=deny, compound=True)
        fixes.append(f)
        comps.append(c)
        blew += int(c["blew"] or c["equity_end"] < 50)
    fp = [x["pnl"] for x in fixes]
    cp = [x["pnl"] for x in comps]
    fd = [x["dd"] for x in fixes]
    cm = [x["min_eq"] for x in comps]
    # primary: fewer blows; then higher fixed median; then higher compound min_eq median; then smaller deny
    return {
        "n_deny": len(deny),
        "blew": blew,
        "fixed_med": round(med(fp), 2),
        "fixed_min": round(min(fp), 2),
        "fixed_avg": round(sum(fp) / len(fp), 2),
        "fixed_dd_med": round(med(fd), 2),
        "comp_med": round(med(cp), 2),
        "comp_min_eq_med": round(med(cm), 2),
        "comp_win": sum(1 for x in cp if x > 0),
        "fixed": fixes,
        "compound": comps,
        "rank_key": (blew, -med(fp), -med(cm), len(deny)),
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(BJ)
    print("load panel…", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs = build_legs(panel)
    print(f"legs={len(legs)}", flush=True)

    # --- deny source windows ---
    sources: dict[str, set[str]] = {}
    source_detail: dict[str, dict[str, dict]] = {}

    # WF-style recent folds
    for i, test_off in enumerate([0, 90, 180]):
        test_end = now - timedelta(days=test_off)
        test_start = test_end - timedelta(days=90)
        train_end = test_start
        train_start = train_end - timedelta(days=180)
        name = f"wf{i}_{train_start.date()}_{train_end.date()}"
        st = coin_stats(legs, ms(train_start), ms(train_end))
        sources[name] = pick_deny(st)
        source_detail[name] = st
        print(f"  source {name}: deny={len(sources[name])}", flush=True)

    # crisis windows (known path blows / meme squeezes)
    crises = [
        ("crisis_2023h2", datetime(2023, 9, 1, tzinfo=BJ), datetime(2024, 4, 1, tzinfo=BJ)),
        ("crisis_2024h2", datetime(2024, 6, 1, tzinfo=BJ), datetime(2024, 12, 1, tzinfo=BJ)),
        ("crisis_2025q1", datetime(2025, 1, 1, tzinfo=BJ), datetime(2025, 4, 1, tzinfo=BJ)),
    ]
    for name, a, b in crises:
        st = coin_stats(legs, ms(a), ms(b))
        sources[name] = pick_deny(st)
        source_detail[name] = st
        print(f"  source {name}: deny={len(sources[name])}", flush=True)

    # stricter crisis: sl>=40% or avg_ret<-1%
    for name, a, b in crises:
        st = coin_stats(legs, ms(a), ms(b))
        strict = set()
        for inst, r in st.items():
            if r["n"] < MIN_N:
                continue
            if r["sl_rate"] >= 0.40 or r["avg_ret"] <= -0.01:
                strict.add(inst)
        sources[name + "_strict"] = strict
        print(f"  source {name}_strict: deny={len(strict)}", flush=True)

    # hit counts across all sources
    hit: dict[str, int] = defaultdict(int)
    for s in sources.values():
        for inst in s:
            hit[inst] += 1

    def by_hits(k: int) -> set[str]:
        return {i for i, n in hit.items() if n >= k}

    # latest 6m "currently toxic" + don't keep if recently good
    latest_train0 = ms(now - timedelta(days=270))
    latest_train1 = ms(now - timedelta(days=90))
    latest_stats = coin_stats(legs, latest_train0, latest_train1)
    latest_deny = pick_deny(latest_stats)
    latest_good = {
        i
        for i, r in latest_stats.items()
        if r["n"] >= MIN_N and r["avg_ret"] > 0 and r["sl_rate"] < 0.30
    }

    wf_keys = [k for k in sources if k.startswith("wf")]
    candidates: dict[str, set[str]] = {
        "none": set(),
        "wf0_only": set(sources[wf_keys[0]]) if wf_keys else set(),
        "hits_ge2": by_hits(2),
        "hits_ge3": by_hits(3),
        "hits_ge4": by_hits(4),
        "union_all": set().union(*sources.values()) if sources else set(),
        "wf_union": set().union(*(sources[k] for k in wf_keys)) if wf_keys else set(),
        "crisis_union": sources["crisis_2023h2"]
        | sources["crisis_2024h2"]
        | sources["crisis_2025q1"],
        "crisis_strict_union": sources["crisis_2023h2_strict"]
        | sources["crisis_2024h2_strict"]
        | sources["crisis_2025q1_strict"],
        "hits2_plus_latest": by_hits(2) | latest_deny,
        "hits3_plus_crisis23": by_hits(3) | sources["crisis_2023h2"] | sources["crisis_2024h2"],
        "hits2_minus_recent_good": by_hits(2) - latest_good,
        "hits3_minus_recent_good": by_hits(3) - latest_good,
        "opt_v1": (by_hits(2) | sources["crisis_2023h2_strict"] | sources["crisis_2024h2_strict"])
        - latest_good,
        "opt_v2": (by_hits(3) | sources["crisis_2023h2"] | sources["crisis_2024h2"] | latest_deny)
        - latest_good,
        "opt_v3": by_hits(2)
        | {
            i
            for i, r in source_detail["crisis_2023h2"].items()
            if r["n"] >= 5 and (r["sl_rate"] >= 0.35 or r["pnl"] < -50)
        }
        | {
            i
            for i, r in source_detail["crisis_2024h2"].items()
            if r["n"] >= 5 and (r["sl_rate"] >= 0.35 or r["pnl"] < -50)
        },
    }
    # previous live union (from file) as baseline if present
    prev = DENY_JSON
    if prev.exists():
        raw = json.loads(prev.read_text(encoding="utf-8"))
        candidates["prev_live_union56"] = set(raw.get("instruments") or [])

    # evaluation windows = same 12 random years as before
    ts_list = sorted({x["ts"] for x in legs})
    data_lo, data_hi = ts_list[0], ts_list[-1]
    t_end = ms(now)
    hi_cap = min(t_end, data_hi + 24 * 3600 * 1000)
    latest_start = hi_cap - YEAR_MS
    rng = random.Random(SEED)
    starts = []
    tries = 0
    while len(starts) < N_SAMPLES and tries < 8000:
        tries += 1
        t0 = rng.randint(data_lo, latest_start)
        if any(abs(t0 - c) < 30 * 24 * 3600 * 1000 for c in starts):
            continue
        n = sum(1 for x in legs if t0 <= x["ts"] < t0 + YEAR_MS)
        if n < 80:
            continue
        starts.append(t0)
    starts = sorted(starts[:N_SAMPLES])
    windows = [(t0, t0 + YEAR_MS) for t0 in starts]
    print(f"eval windows={len(windows)}", flush=True)
    for i, (t0, t1) in enumerate(windows, 1):
        print(
            f"  [{i:02d}] {datetime.fromtimestamp(t0/1000,tz=BJ).date()} → "
            f"{datetime.fromtimestamp(t1/1000,tz=BJ).date()}",
            flush=True,
        )

    results = {}
    for name, deny in candidates.items():
        print(f"score {name} n={len(deny)}…", flush=True)
        results[name] = score_deny(legs, deny, windows)
        results[name]["bases"] = sorted(x.split("-")[0] for x in deny)

    ranked = sorted(results.items(), key=lambda kv: kv[1]["rank_key"])
    best_name, best = ranked[0]
    best_deny = candidates[best_name]

    lines = [
        "Deny 优化（多窗口提炼 → 12段一年样本择优）",
        f"eq0={EQ0} seed={SEED} criteria n≥{MIN_N} avg_ret<0|sl≥{DENY_SL:.0%}",
        "排序: blew↑ → fixed_med↓惩罚 → min_eq_med → deny_n",
        "",
        "=== 候选对比 ===",
    ]
    for name, r in ranked:
        mark = " << BEST" if name == best_name else ""
        lines.append(
            f"{name:<28} n={r['n_deny']:3d} blew={r['blew']}/12 "
            f"fixMed={r['fixed_med']:+8.1f} fixMin={r['fixed_min']:+8.1f} "
            f"fixDDmed={r['fixed_dd_med']:5.1f} "
            f"compMed={r['comp_med']:+10.1f} minEqMed={r['comp_min_eq_med']:7.1f} "
            f"compWin={r['comp_win']}/12{mark}"
        )

    lines += [
        "",
        f"=== 选用 {best_name} (n={len(best_deny)}) ===",
        ", ".join(sorted(x.split("-")[0] for x in best_deny)),
        "",
        "=== BEST 各年样本 ===",
    ]
    for i, (t0, t1) in enumerate(windows):
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        f = best["fixed"][i]
        c = best["compound"][i]
        lines.append(
            f"[{i+1:02d}] {d0}→{d1}  "
            f"F pnl={f['pnl']:+8.1f} DD={f['dd']:5.1f}%  "
            f"C pnl={c['pnl']:+12.1f} min={c['min_eq']:7.1f} blew={c['blew']}"
        )

    # write deny
    detail = []
    for inst in sorted(best_deny):
        # prefer latest stats, else any
        r = latest_stats.get(inst)
        if r is None:
            for st in source_detail.values():
                if inst in st:
                    r = st[inst]
                    break
        detail.append(
            {
                "base": inst.split("-")[0],
                "inst": inst,
                "n": None if r is None else r["n"],
                "avg_ret_pct": None if r is None else round(r["avg_ret"] * 100, 3),
                "sl_rate_pct": None if r is None else round(r["sl_rate"] * 100, 2),
                "hits": hit.get(inst, 0),
            }
        )

    payload = {
        "generated": now.strftime("%Y-%m-%d %H:%M:%S%z"),
        "method": f"optimize_deny::{best_name}",
        "criteria": {
            "min_n": MIN_N,
            "deny_sl_ge": DENY_SL,
            "select": best_name,
            "rank": "blew, -fixed_med, -comp_min_eq_med, n_deny",
            "eval_seed": SEED,
            "eval_n_years": N_SAMPLES,
        },
        "score": {k: v for k, v in best.items() if k not in ("fixed", "compound", "bases", "rank_key")},
        "n": len(best_deny),
        "instruments": sorted(best_deny),
        "bases": sorted(x.split("-")[0] for x in best_deny),
        "detail": detail,
        "compare_top": [
            {
                "name": n,
                "n_deny": results[n]["n_deny"],
                "blew": results[n]["blew"],
                "fixed_med": results[n]["fixed_med"],
                "comp_min_eq_med": results[n]["comp_min_eq_med"],
            }
            for n, _ in ranked[:8]
        ],
    }
    DENY_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # allow = latest good not in deny
    allow = sorted(
        i
        for i, r in latest_stats.items()
        if r["n"] >= MIN_N
        and r["avg_ret"] > 0
        and r["sl_rate"] < 0.40
        and i not in best_deny
    )
    allow_payload = {
        "generated": payload["generated"],
        "method": "latest_6m_good_minus_opt_deny",
        "n": len(allow),
        "instruments": allow,
        "bases": [x.split("-")[0] for x in allow],
    }
    ALLOW_JSON.write_text(json.dumps(allow_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    report = {
        "best": best_name,
        "deny_n": len(best_deny),
        "results": {
            k: {kk: vv for kk, vv in v.items() if kk not in ("fixed", "compound")}
            for k, v in results.items()
        },
        "windows": [
            {
                "start": datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d"),
                "end": datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d"),
            }
            for t0, t1 in windows
        ],
        "payload": payload,
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {DENY_JSON}", flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
