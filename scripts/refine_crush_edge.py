#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Within kept crush strategy, mine extra keys to raise PnL / cut DD. Backtest only."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_free_board_trades as mine  # noqa: E402

OUT = ROOT / "runs" / "refine_crush_edge.json"
REC = ROOT / "runs" / "recommend_crush_refine.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 2.0
FEE = 0.0005

# baseline kept strategy
BASE_GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "max_abs_ret": 0.20,
    "min_abs_ret": 0.03,
    "skip_btc_up": True,
}
TOP_N = 5


def build_day_trades(panel, lever=LEVER):
    mine.LEVER = lever
    snaps = bj.build_snaps(panel, bj_hour=1, min_day_vol=mine.MIN_DAY)
    legs = mine.free_legs(snaps, 1)
    # only crush top5 passing base gates
    xs = [
        x
        for x in legs
        if x["kind"] == "crush_short_lose"
        and x["top_n"] == TOP_N
        and mine.pass_gate(x, BASE_GATES)
    ]
    by_ts: dict[int, list[dict]] = defaultdict(list)
    for x in xs:
        by_ts[x["ts"]].append(x)

    days = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        margin = EQ0 / max(len(grp), 1)
        pnl = 0.0
        for x in grp:
            notional = margin * lever
            fees = notional * FEE * 2
            pnl += notional * x["fwd_ret"] - fees
        # day-level features (from first leg / aggregate)
        vols = [x["vol"] for x in grp]
        absrs = [x["abs_rank_ret"] for x in grp]
        days.append(
            {
                "ts": ts,
                "day": datetime.fromtimestamp(ts / 1000, tz=BJ).strftime("%Y-%m-%d"),
                "weekday": grp[0]["weekday"],
                "day_pnl": pnl,
                "win": pnl > 0,
                "n_legs": len(grp),
                "btc_ret": grp[0]["btc_ret"],
                "eth_ret": grp[0]["eth_ret"],
                "dispersion": grp[0]["dispersion"],
                "avg_abs_ret": sum(absrs) / len(absrs),
                "max_abs_ret": max(absrs),
                "min_abs_ret": min(absrs),
                "avg_vol": sum(vols) / len(vols),
                "min_vol": min(vols),
                "meme_frac": sum(1 for x in grp if x["is_meme"]) / len(grp),
                "major_frac": sum(1 for x in grp if x["is_major"]) / len(grp),
                "avg_fwd": sum(x["fwd_ret"] for x in grp) / len(grp),
                "legs": grp,
            }
        )
    return days, snaps


def run_days(days):
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    for d in days:
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "equity1": round(eq, 2),
    }


def window(days, n):
    return days if len(days) <= n else days[-n:]


def segs(days, n_seg=6):
    out = []
    goods = 0
    for s in range(n_seg):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_days(chunk)
        out.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": [round(x, 1) for x in out]}


def bucket(days, key_fn, title):
    b = defaultdict(list)
    for d in days:
        b[key_fn(d)].append(d)
    rows = []
    print(f"\n-- {title} --", flush=True)
    for k, xs in b.items():
        r = run_days(xs)
        # also avg day pnl
        avg = sum(x["day_pnl"] for x in xs) / len(xs)
        row = {"bucket": k, "n": len(xs), "avg": round(avg, 2), **r}
        rows.append(row)
    rows.sort(key=lambda x: x["avg"], reverse=True)
    for r in rows:
        tag = "KEEP" if r["avg"] > 1 and r["n"] >= 12 else ("KICK" if r["avg"] < -1 and r["n"] >= 12 else "....")
        print(
            f"  {tag} {str(r['bucket']):22s} n={r['n']:3d} avg={r['avg']:7.2f} "
            f"win={r['win']:5.1f}% sum≈{r['pnl']:8.1f}",
            flush=True,
        )
    return rows


def apply_extra(d, extra: dict) -> bool:
    if extra.get("skip_weekend") and d["weekday"] >= 5:
        return False
    if extra.get("only_weekend") and d["weekday"] < 5:
        return False
    if extra.get("skip_btc_down") and (d["btc_ret"] or 0) < -0.01:
        return False
    if extra.get("require_btc_flat") and abs(d["btc_ret"] or 0) > 0.01:
        return False
    if extra.get("require_btc_down") and not ((d["btc_ret"] or 0) < -0.01):
        return False
    if extra.get("skip_eth_up") and (d["eth_ret"] or 0) > 0.015:
        return False
    if extra.get("skip_eth_down") and (d["eth_ret"] or 0) < -0.015:
        return False
    if extra.get("min_disp") is not None and d["dispersion"] < extra["min_disp"]:
        return False
    if extra.get("max_disp") is not None and d["dispersion"] >= extra["max_disp"]:
        return False
    if extra.get("min_avg_abs") is not None and d["avg_abs_ret"] < extra["min_avg_abs"]:
        return False
    if extra.get("max_avg_abs") is not None and d["avg_abs_ret"] >= extra["max_avg_abs"]:
        return False
    if extra.get("min_avg_vol") is not None and d["avg_vol"] < extra["min_avg_vol"]:
        return False
    if extra.get("max_meme_frac") is not None and d["meme_frac"] > extra["max_meme_frac"]:
        return False
    if extra.get("min_meme_frac") is not None and d["meme_frac"] < extra["min_meme_frac"]:
        return False
    if extra.get("max_major_frac") is not None and d["major_frac"] > extra["max_major_frac"]:
        return False
    if extra.get("skip_mon") and d["weekday"] == 0:
        return False
    if extra.get("skip_fri") and d["weekday"] == 4:
        return False
    # consecutive loss cool-down handled outside
    return True


def run_with_extra(days, extra, cool_after_loss: int = 0):
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = skipped = 0
    cool = 0
    for d in days:
        if cool > 0:
            cool -= 1
            skipped += 1
            continue
        if not apply_extra(d, extra):
            skipped += 1
            continue
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if cool_after_loss and d["day_pnl"] <= 0:
            cool = cool_after_loss
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "skipped": skipped,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "equity1": round(eq, 2),
    }


def eval_extra(days, extra, cool=0):
    windows = {}
    for d in (30, 60, 90, 180):
        # need sequential filter on windowed days
        chunk = window(days, d)
        windows[f"{d}d"] = run_with_extra(chunk, extra, cool_after_loss=cool)
    # segments
    seg_pnls = []
    goods = 0
    for s in range(6):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = run_with_extra(chunk, extra, cool_after_loss=cool)
        seg_pnls.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    w180 = windows["180d"]
    base180 = run_with_extra(window(days, 180), {}, 0)
    green = windows["60d"]["pnl"] > 0 and w180["pnl"] > 0
    # score: prefer higher pnl, lower dd vs baseline
    score = w180["pnl"] - 2.2 * w180["dd"]
    if w180["dd"] < base180["dd"]:
        score += 40
    if w180["pnl"] >= base180["pnl"] * 0.9:
        score += 30
    if green:
        score += 50
    if goods == len(seg_pnls) and len(seg_pnls) >= 3:
        score += 40
    return {
        "extra": {**extra, "cool_after_loss": cool},
        "windows": windows,
        "segments": {"green_segs": f"{goods}/{len(seg_pnls)}", "seg_pnls": [round(x, 1) for x in seg_pnls]},
        "green_long": green,
        "baseline_180": base180,
        "dd_delta": round(w180["dd"] - base180["dd"], 2),
        "pnl_delta": round(w180["pnl"] - base180["pnl"], 2),
        "score": round(score, 2),
    }


def main() -> int:
    panel = diag.load_panel()
    days, _ = build_day_trades(panel, LEVER)
    print(f"baseline days={len(days)}", flush=True)
    base = run_days(days)
    print("full", base, "segs", segs(days), flush=True)
    for d in (30, 60, 90, 180):
        print(f"  {d}d", run_days(window(days, d)), flush=True)

    buckets = {
        "weekday": bucket(days, lambda d: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][d["weekday"]], "weekday"),
        "session": bucket(days, lambda d: "weekend" if d["weekday"] >= 5 else "weekday", "session"),
        "btc": bucket(
            days,
            lambda d: (
                "btc_up"
                if (d["btc_ret"] or 0) > 0.01
                else "btc_down"
                if (d["btc_ret"] or 0) < -0.01
                else "btc_flat"
            ),
            "btc (already skip up)",
        ),
        "eth": bucket(
            days,
            lambda d: (
                "eth_up"
                if (d["eth_ret"] or 0) > 0.015
                else "eth_down"
                if (d["eth_ret"] or 0) < -0.015
                else "eth_flat"
            ),
            "eth",
        ),
        "disp": bucket(
            days,
            lambda d: (
                "8-12%"
                if d["dispersion"] < 0.12
                else "12-20%"
                if d["dispersion"] < 0.20
                else ">=20%"
            ),
            "dispersion",
        ),
        "abs": bucket(
            days,
            lambda d: (
                "3-6%"
                if d["avg_abs_ret"] < 0.06
                else "6-10%"
                if d["avg_abs_ret"] < 0.10
                else "10-15%"
                if d["avg_abs_ret"] < 0.15
                else ">=15%"
            ),
            "avg_abs_ret",
        ),
        "vol": bucket(
            days,
            lambda d: (
                "20-40m"
                if d["avg_vol"] < 40e6
                else "40-80m"
                if d["avg_vol"] < 80e6
                else ">=80m"
            ),
            "avg_vol",
        ),
        "meme": bucket(
            days,
            lambda d: (
                "no_meme"
                if d["meme_frac"] == 0
                else "some_meme"
                if d["meme_frac"] < 0.6
                else "meme_heavy"
            ),
            "meme_frac",
        ),
        "major": bucket(
            days,
            lambda d: "has_major" if d["major_frac"] > 0 else "no_major",
            "major",
        ),
    }

    # candidate extras from buckets
    cands = [
        ("baseline", {}, 0),
        ("skip_weekend", {"skip_weekend": True}, 0),
        ("only_weekend", {"only_weekend": True}, 0),
        ("skip_mon", {"skip_mon": True}, 0),
        ("skip_fri", {"skip_fri": True}, 0),
        ("skip_eth_up", {"skip_eth_up": True}, 0),
        ("skip_eth_down", {"skip_eth_down": True}, 0),
        ("require_btc_flat", {"require_btc_flat": True}, 0),
        ("require_btc_down", {"require_btc_down": True}, 0),
        ("min_disp_12", {"min_disp": 0.12}, 0),
        ("min_disp_15", {"min_disp": 0.15}, 0),
        ("max_disp_20", {"max_disp": 0.20}, 0),
        ("abs_6_15", {"min_avg_abs": 0.06, "max_avg_abs": 0.15}, 0),
        ("abs_ge6", {"min_avg_abs": 0.06}, 0),
        ("abs_ge8", {"min_avg_abs": 0.08}, 0),
        ("vol_ge40m", {"min_avg_vol": 40e6}, 0),
        ("vol_ge80m", {"min_avg_vol": 80e6}, 0),
        ("no_meme", {"max_meme_frac": 0.0}, 0),
        ("meme_light", {"max_meme_frac": 0.4}, 0),
        ("meme_ok_heavy", {"min_meme_frac": 0.4}, 0),
        ("no_major", {"max_major_frac": 0.0}, 0),
        ("cool1", {}, 1),
        ("cool2", {}, 2),
        # combos
        ("disp15+vol40", {"min_disp": 0.15, "min_avg_vol": 40e6}, 0),
        ("abs6_15+skip_eth_up", {"min_avg_abs": 0.06, "max_avg_abs": 0.15, "skip_eth_up": True}, 0),
        ("skip_weekend+disp15", {"skip_weekend": True, "min_disp": 0.15}, 0),
        ("skip_mon+fri+disp12", {"skip_mon": True, "skip_fri": True, "min_disp": 0.12}, 0),
        ("btc_down+disp15", {"require_btc_down": True, "min_disp": 0.15}, 0),
        ("vol40+meme_light", {"min_avg_vol": 40e6, "max_meme_frac": 0.4}, 0),
        ("abs_ge6+vol40+cool1", {"min_avg_abs": 0.06, "min_avg_vol": 40e6}, 1),
        ("disp12+abs6_15+cool1", {"min_disp": 0.12, "min_avg_abs": 0.06, "max_avg_abs": 0.15}, 1),
        ("no_major+disp15", {"max_major_frac": 0.0, "min_disp": 0.15}, 0),
        ("skip_eth_down+abs_ge6", {"skip_eth_down": True, "min_avg_abs": 0.06}, 0),
    ]

    scored = []
    for name, extra, cool in cands:
        r = eval_extra(days, extra, cool)
        r["name"] = name
        scored.append(r)

    scored.sort(key=lambda x: x["score"], reverse=True)
    print("\n=== RANKED EXTRAS (vs baseline) ===", flush=True)
    for r in scored[:15]:
        w = r["windows"]["180d"]
        print(
            f"{r['name']:28s} 180={w['pnl']:8.1f} dd={w['dd']:6.2f} "
            f"Δpnl={r['pnl_delta']:+7.1f} Δdd={r['dd_delta']:+6.2f} "
            f"n={w['n']:3d} segs={r['segments']['green_segs']} "
            f"gL={r['green_long']} score={r['score']}",
            flush=True,
        )

    # pick: green_long, dd improved or pnl up with dd not much worse, segs mostly green
    def pick_key(r):
        w = r["windows"]["180d"]
        g, n = r["segments"]["green_segs"].split("/")
        full = 1 if g == n and int(n) >= 3 else 0
        dd_ok = 1 if w["dd"] <= 28 else 0
        return (
            1 if r["green_long"] else 0,
            full,
            dd_ok,
            r["score"],
            -w["dd"],
            w["pnl"],
        )

    scored_sorted = sorted(scored, key=pick_key, reverse=True)
    best = scored_sorted[0]
    # also best dd-cut with pnl>=90% baseline
    base180 = scored[0]["baseline_180"] if False else run_with_extra(window(days, 180), {}, 0)
    # find baseline entry
    base_row = next(x for x in scored if x["name"] == "baseline")
    base180 = base_row["windows"]["180d"]

    dd_cutters = [
        r
        for r in scored
        if r["green_long"]
        and r["windows"]["180d"]["pnl"] >= base180["pnl"] * 0.85
        and r["windows"]["180d"]["dd"] < base180["dd"] - 1
    ]
    dd_cutters.sort(key=lambda r: (r["windows"]["180d"]["dd"], -r["windows"]["180d"]["pnl"]))

    pnl_boosters = [
        r
        for r in scored
        if r["green_long"]
        and r["windows"]["180d"]["pnl"] > base180["pnl"]
        and r["windows"]["180d"]["dd"] <= base180["dd"] + 5
    ]
    pnl_boosters.sort(key=lambda r: -r["windows"]["180d"]["pnl"])

    report = {
        "baseline_gates": BASE_GATES,
        "lever": LEVER,
        "n_days": len(days),
        "baseline": {
            "full": base,
            "windows": {f"{d}d": run_days(window(days, d)) for d in (30, 60, 90, 180)},
            "segments": segs(days),
        },
        "buckets": buckets,
        "ranked": [
            {
                "name": r["name"],
                "extra": r["extra"],
                "windows": r["windows"],
                "segments": r["segments"],
                "pnl_delta": r["pnl_delta"],
                "dd_delta": r["dd_delta"],
                "score": r["score"],
                "green_long": r["green_long"],
            }
            for r in scored[:20]
        ],
        "best_score": best,
        "best_dd_cut": dd_cutters[0] if dd_cutters else None,
        "best_pnl_boost": pnl_boosters[0] if pnl_boosters else None,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    rec = {
        "name": "crush_refine_keys",
        "live": False,
        "base_strategy": "BJ01 crush_short_lose Top5 + skip_btc_up + disp>=8% + vol>=20m + abs 3~20%",
        "lever": LEVER,
        "baseline_180": base180,
        "new_keys": {
            "best_overall": {
                "name": best["name"],
                "extra": best["extra"],
                "windows": best["windows"],
                "segments": best["segments"],
                "pnl_delta": best["pnl_delta"],
                "dd_delta": best["dd_delta"],
            },
            "best_cut_dd": (
                {
                    "name": dd_cutters[0]["name"],
                    "extra": dd_cutters[0]["extra"],
                    "windows": dd_cutters[0]["windows"],
                    "segments": dd_cutters[0]["segments"],
                    "pnl_delta": dd_cutters[0]["pnl_delta"],
                    "dd_delta": dd_cutters[0]["dd_delta"],
                }
                if dd_cutters
                else None
            ),
            "best_boost_pnl": (
                {
                    "name": pnl_boosters[0]["name"],
                    "extra": pnl_boosters[0]["extra"],
                    "windows": pnl_boosters[0]["windows"],
                    "pnl_delta": pnl_boosters[0]["pnl_delta"],
                    "dd_delta": pnl_boosters[0]["dd_delta"],
                }
                if pnl_boosters
                else None
            ),
        },
        "bucket_hints": {
            "keep": [b for b in buckets.get("abs", []) if b["avg"] > 1][:5],
            "kick": [b for b in buckets.get("abs", []) if b["avg"] < -1][:5],
        },
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== BEST OVERALL ===", best["name"], best["extra"], flush=True)
    print(best["windows"], flush=True)
    print("Δ", best["pnl_delta"], best["dd_delta"], best["segments"], flush=True)
    if dd_cutters:
        print("\n=== BEST DD CUT ===", dd_cutters[0]["name"], dd_cutters[0]["extra"], flush=True)
        print(dd_cutters[0]["windows"]["180d"], "Δdd", dd_cutters[0]["dd_delta"], flush=True)
    if pnl_boosters:
        print("\n=== BEST PNL BOOST ===", pnl_boosters[0]["name"], flush=True)
        print(pnl_boosters[0]["windows"]["180d"], "Δpnl", pnl_boosters[0]["pnl_delta"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
