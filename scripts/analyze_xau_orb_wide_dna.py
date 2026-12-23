#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Relax ORB entries → large trade sample → win DNA → keep filters.

Pipeline:
1) Wide signal (no 1H gate, multi breaks/day, wider session, short cool)
2) Enrich features on all trades (~1y+)
3) Bucket win/loss DNA
4) Search keep-filters; train/test split robustness
5) Re-sim best filters on year windows
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from analyze_xau_orb_trade_dna import build_context, enrich  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "analyze_xau_orb_wide_dna.json"
REC = ROOT / "runs" / "recommend_xau_orb_wide_dna.json"
base.CT = 0.001

SL, RR = 22.0, 1.2
# short cool + risk so we can stack many trades without blowing equity instantly
SK = dict(max_hold=360, cool=10, risk_frac=0.015, margin_cap=0.35, equity0=500.0)


def make_orb_wide(
    candles,
    *,
    sl_pts=SL,
    rr=RR,
    orb_start=7,
    orb_end=8,
    trade_end=20,
    min_range=1.0,
    max_range=60.0,
    max_per_day=6,
):
    """Very open ORB: both sides, many breaks/day, long session. 1H bias only as feature."""
    _o, h, l, c = base.prep(candles)
    day_orb = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if orb_start <= hr < orb_end:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))

    day_count = defaultdict(int)
    # prevent same-bar spam: after a fill, require re-entry into range before next break
    last_side = {}

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < orb_end or hr >= trade_end:
            return None
        day = ts // 86400000
        if day not in day_orb:
            return None
        orb_h, orb_l = day_orb[day]
        rng = orb_h - orb_l
        if rng < min_range or rng > max_range:
            return None
        if day_count[day] >= max_per_day:
            return None
        entry = float(rows[i + 1][1])

        # breakout cross only
        if c[i] > orb_h and c[i - 1] <= orb_h:
            # optional: require was inside recently (always true on cross)
            day_count[day] += 1
            last_side[day] = "buy"
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < orb_l and c[i - 1] >= orb_l:
            day_count[day] += 1
            last_side[day] = "sell"
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def stats(xs, equity0=500.0):
    if not xs:
        return {"n": 0, "pnl": 0.0, "wr": 0.0, "dd": 0.0, "avg": 0.0}
    eq = equity0
    peak = eq
    dd = 0.0
    xs = sorted(xs, key=lambda t: t["entry_ts"])
    for t in xs:
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
    n = len(xs)
    wins = sum(1 for t in xs if t["pnl"] > 0)
    pnl = sum(t["pnl"] for t in xs)
    return {
        "n": n,
        "pnl": round(pnl, 1),
        "wr": round(wins / n * 100, 1),
        "dd": round(dd, 1),
        "avg": round(pnl / n, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 1),
    }


def bucket(feats, key, bins=None, min_n=20):
    groups = defaultdict(list)
    for f in feats:
        v = f.get(key)
        if v is None:
            continue
        if bins is None:
            groups[v].append(f)
        else:
            for lo, hi, lab in bins:
                if lo <= v < hi:
                    groups[lab].append(f)
                    break
    rows = []
    for lab, xs in sorted(groups.items(), key=lambda x: str(x[0])):
        if len(xs) < min_n:
            continue
        n = len(xs)
        wr = sum(1 for x in xs if x["win"]) / n * 100
        pnl = sum(x["pnl"] for x in xs)
        rows.append(
            {
                "bucket": lab,
                "n": n,
                "wr": round(wr, 1),
                "pnl": round(pnl, 1),
                "avg": round(pnl / n, 2),
            }
        )
    return rows


def enrich_extra(feats, candles, ctx):
    """Add 1H align / 15m bias / against-trend flags (not used at entry)."""
    bias15 = tf_bias_map(candles, 15)
    bias60 = ctx["bias60"]
    out = []
    for f in feats:
        ts = f["entry_ts"]
        b60 = bias60.get(ts, "flat")
        b15 = bias15.get(ts, "flat")
        align1h = 1 if b60 == f["side"] else (0 if b60 == "flat" else -1)
        align15 = 1 if b15 == f["side"] else (0 if b15 == "flat" else -1)
        f2 = {
            **f,
            "align1h": align1h,
            "align15": align15,
            "bias60": b60,
            "bias15": b15,
            "with_trend": align1h == 1,
            "against_trend": align1h == -1,
        }
        out.append(f2)
    return out


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    # use all available with tiny warmup trim for cut
    warm = rows
    cut_ts = int(warm[5 * 1440][0]) if len(warm) > 10 * 1440 else int(warm[0][0])
    print(f"bars={len(warm)} days≈{len(warm)/1440:.1f}", flush=True)

    sig = make_orb_wide(warm)
    trades = [t for t in sim_trades(warm, sig, **SK) if t["entry_ts"] >= cut_ts]
    print(f"WIDE trades={len(trades)} pnl={sum(t['pnl'] for t in trades):.1f}", flush=True)

    ctx = build_context(warm)
    feats = enrich(trades, warm, ctx)
    feats = enrich_extra(feats, warm, ctx)
    print(f"enriched={len(feats)} wins={sum(1 for f in feats if f['win'])}", flush=True)

    base_all = stats(feats)

    analyses = {
        "orb_rng": bucket(
            feats,
            "orb_rng",
            [(0, 3, "<3"), (3, 5, "3-5"), (5, 8, "5-8"), (8, 12, "8-12"), (12, 18, "12-18"), (18, 25, "18-25"), (25, 40, "25-40"), (40, 99, ">=40")],
        ),
        "hour": bucket(feats, "hour", min_n=15),
        "weekday": bucket(feats, "weekday", min_n=15),
        "atr15": bucket(
            feats,
            "atr15",
            [(0, 1.5, "<1.5"), (1.5, 2.5, "1.5-2.5"), (2.5, 3.5, "2.5-3.5"), (3.5, 5, "3.5-5"), (5, 8, "5-8"), (8, 99, ">=8")],
        ),
        "brk_pts": bucket(
            feats,
            "brk_pts",
            [(-1, 0.3, "<0.3"), (0.3, 0.8, "0.3-0.8"), (0.8, 1.5, "0.8-1.5"), (1.5, 3, "1.5-3"), (3, 6, "3-6"), (6, 99, ">=6")],
        ),
        "gap60_bps_abs": bucket(
            [{**f, "gap60_abs": abs(f["gap60_bps"])} for f in feats],
            "gap60_abs",
            [(0, 5, "<5"), (5, 15, "5-15"), (15, 30, "15-30"), (30, 60, "30-60"), (60, 999, ">=60")],
        ),
        "align1h": bucket(feats, "align1h", min_n=15),
        "align15": bucket(feats, "align15", min_n=15),
        "mins_from_8": bucket(
            feats,
            "mins_from_8",
            [(0, 30, "0-30m"), (30, 90, "30-90m"), (90, 180, "90-180m"), (180, 360, "180-360m"), (360, 900, ">=360m")],
        ),
        "prev_day_rng": bucket(
            feats,
            "prev_day_rng",
            [(0, 20, "<20"), (20, 40, "20-40"), (40, 60, "40-60"), (60, 100, "60-100"), (100, 999, ">=100")],
        ),
        "side": bucket(feats, "side", min_n=15),
        "why": bucket(feats, "why", min_n=15),
        "with_trend": bucket(feats, "with_trend", min_n=15),
    }

    print("\n=== WIDE buckets ===", flush=True)
    keep_traits, kick_traits = [], []
    for name, rows_ in analyses.items():
        print(f"\n-- {name} --", flush=True)
        for r in rows_:
            print(f"  {r['bucket']}: n={r['n']} wr={r['wr']}% pnl={r['pnl']} avg={r['avg']}", flush=True)
        if not rows_:
            continue
        good = max(rows_, key=lambda r: r["avg"])
        bad = min(rows_, key=lambda r: r["avg"])
        if good["avg"] > 0 and good["n"] >= 30:
            keep_traits.append({"feature": name, **good})
        if bad["avg"] < 0 and bad["n"] >= 25:
            kick_traits.append({"feature": name, **bad})

    # Atomic predicates (keep if True)
    atoms = {
        "align1h": lambda f: f["align1h"] == 1,
        "not_against1h": lambda f: f["align1h"] != -1,
        "align15": lambda f: f["align15"] == 1,
        "rng_ge5": lambda f: f["orb_rng"] >= 5,
        "rng_5_25": lambda f: 5 <= f["orb_rng"] < 25,
        "rng_8_18": lambda f: 8 <= f["orb_rng"] < 18,
        "not_hour10": lambda f: f["hour"] != 10,
        "hour_8_9_or_11_14": lambda f: f["hour"] in (8, 9, 11, 12, 13, 14),
        "hour_11_14": lambda f: f["hour"] in (11, 12, 13, 14),
        "not_mins_90_180": lambda f: not (90 <= f["mins_from_8"] < 180),
        "mins_ge180": lambda f: f["mins_from_8"] >= 180,
        "brk_lt1_5": lambda f: f["brk_pts"] < 1.5,
        "brk_lt0_8": lambda f: f["brk_pts"] < 0.8,
        "not_brk_1_5_3": lambda f: not (1.5 <= f["brk_pts"] < 3),
        "atr15_ge3_5": lambda f: f["atr15"] >= 3.5,
        "atr15_ge5": lambda f: f["atr15"] >= 5,
        "gap_abs_ge15": lambda f: abs(f["gap60_bps"]) >= 15,
        "gap_abs_ge30": lambda f: abs(f["gap60_bps"]) >= 30,
        "not_friday": lambda f: f["weekday"] != 4,
        "not_sun": lambda f: f["weekday"] != 6,
        "trade_end16": lambda f: f["hour"] < 16,
    }

    # train / test split by time
    feats_sorted = sorted(feats, key=lambda t: t["entry_ts"])
    split = int(len(feats_sorted) * 0.6)
    train, test = feats_sorted[:split], feats_sorted[split:]
    print(f"\ntrain={len(train)} test={len(test)}", flush=True)

    def eval_pred(pred, xs):
        kept = [f for f in xs if pred(f)]
        kicked = [f for f in xs if not pred(f)]
        sk = stats(kept)
        return {
            "kept": sk,
            "kicked_n": len(kicked),
            "kicked_pnl": round(sum(t["pnl"] for t in kicked), 1),
            "delta_vs_raw": round(sk["pnl"] - stats(xs)["pnl"], 1),
        }

    # single atoms on train
    atom_rank = []
    for name, pred in atoms.items():
        tr = eval_pred(pred, train)
        te = eval_pred(pred, test)
        atom_rank.append(
            {
                "name": name,
                "train": tr,
                "test": te,
                "test_avg": te["kept"]["avg"],
                "test_pnl": te["kept"]["pnl"],
                "robust": te["kept"]["pnl"] > stats(test)["pnl"] and te["kept"]["avg"] > 0,
            }
        )
    atom_rank.sort(key=lambda x: (x["robust"], x["test_avg"], x["test_pnl"]), reverse=True)

    print("\n=== top atoms (by test) ===", flush=True)
    for a in atom_rank[:12]:
        print(
            f"  {a['name']}: test n={a['test']['kept']['n']} avg={a['test']['kept']['avg']} "
            f"pnl={a['test']['kept']['pnl']} dd={a['test']['kept']['dd']} robust={a['robust']}",
            flush=True,
        )

    # combo search: take top robust atoms + known good, try combos of 2-4
    seed = [a["name"] for a in atom_rank if a["robust"]][:8]
    if len(seed) < 4:
        seed = [a["name"] for a in atom_rank[:10]]
    # force include align1h / rng / hour if present
    for must in ("align1h", "rng_ge5", "not_hour10", "trade_end16"):
        if must in atoms and must not in seed:
            seed.append(must)

    combos = []
    for k in (1, 2, 3, 4):
        for names in combinations(seed[:10], k):
            preds = [atoms[n] for n in names]

            def pred(f, _ps=preds):
                return all(p(f) for p in _ps)

            tr = eval_pred(pred, train)
            te = eval_pred(pred, test)
            all_s = eval_pred(pred, feats_sorted)
            # require test green avg and beat raw test pnl, enough trades
            if te["kept"]["n"] < 40:
                continue
            score = (
                (1 if te["kept"]["pnl"] > stats(test)["pnl"] else 0)
                + (1 if te["kept"]["avg"] > 0.5 else 0)
                + (1 if all_s["kept"]["pnl"] > 0 else 0)
            )
            combos.append(
                {
                    "rules": list(names),
                    "train": tr["kept"],
                    "test": te["kept"],
                    "all": all_s["kept"],
                    "kicked_pnl_all": all_s["kicked_pnl"],
                    "score": score,
                    "test_delta": te["delta_vs_raw"],
                }
            )

    combos.sort(
        key=lambda x: (
            x["score"],
            x["test"]["avg"],
            x["test"]["pnl"],
            -x["test"]["dd"],
            x["all"]["pnl"],
        ),
        reverse=True,
    )

    print("\n=== top combos ===", flush=True)
    for c in combos[:15]:
        print(
            f"  {c['rules']}: test={c['test']['pnl']}/{c['test']['n']}avg={c['test']['avg']} "
            f"all={c['all']['pnl']}/{c['all']['n']} dd={c['all']['dd']} kick={c['kicked_pnl_all']}",
            flush=True,
        )

    # Year-window re-sim with live signal for top 3 combos
    def make_filtered(rule_names):
        preds = [atoms[n] for n in rule_names]

        def maker(candles):
            # rebuild wide logic here so day_count only increments on accepted fills
            _o, _h, _l, c = base.prep(candles)
            day_orb = {}
            for row in candles:
                ts = int(row[0])
                hr = utc_hour(ts)
                day = ts // 86400000
                if 7 <= hr < 8:
                    if day not in day_orb:
                        day_orb[day] = [float("-inf"), float("inf")]
                    day_orb[day][0] = max(day_orb[day][0], float(row[2]))
                    day_orb[day][1] = min(day_orb[day][1], float(row[3]))
            ctx_l = build_context(candles)
            bias15 = tf_bias_map(candles, 15)
            day_count = defaultdict(int)

            def signal_fn(i, rows):
                if i < 200:
                    return None
                ts = int(rows[i][0])
                hr = utc_hour(ts)
                if hr < 8 or hr >= 20:
                    return None
                day = ts // 86400000
                orb = day_orb.get(day)
                if not orb:
                    return None
                orb_h, orb_l = orb
                rng = orb_h - orb_l
                if rng < 1.0 or rng > 60.0:
                    return None
                if day_count[day] >= 6:
                    return None
                side = None
                if c[i] > orb_h and c[i - 1] <= orb_h:
                    side = "buy"
                elif c[i] < orb_l and c[i - 1] >= orb_l:
                    side = "sell"
                else:
                    return None
                entry = float(rows[i + 1][1])
                if side == "buy":
                    brk = float(c[i]) - orb_h
                    gap = ctx_l["gap60"][i]
                    sl, tp = entry - SL, entry + SL * RR
                else:
                    brk = orb_l - float(c[i])
                    gap = -ctx_l["gap60"][i]
                    sl, tp = entry + SL, entry - SL * RR
                b60 = ctx_l["bias60"].get(ts, "flat")
                b15 = bias15.get(ts, "flat")
                align1h = 1 if b60 == side else (0 if b60 == "flat" else -1)
                align15 = 1 if b15 == side else (0 if b15 == "flat" else -1)
                feat = {
                    "side": side,
                    "orb_rng": rng,
                    "hour": hr,
                    "mins_from_8": (hr - 8) * 60 + ((ts // 1000) % 3600) // 60,
                    "weekday": (day + 4) % 7,
                    "atr15": ctx_l["atr15"][i],
                    "brk_pts": brk,
                    "gap60_bps": gap,
                    "align1h": align1h,
                    "align15": align15,
                    "prev_day_rng": None,
                }
                prev = ctx_l["day_hl"].get(day - 1)
                if prev:
                    feat["prev_day_rng"] = prev[0] - prev[1]
                if not all(p(feat) for p in preds):
                    return None
                day_count[day] += 1
                return (side, entry, sl, tp, None)

            return signal_fn

        return maker

    # Use slightly tighter SK for filtered year eval (closer to production risk)
    SK_EVAL = dict(max_hold=360, cool=15, risk_frac=0.03, margin_cap=0.5, equity0=500.0)

    def year_windows(maker):
        out = {}
        for d in (30, 60, 180, 365):
            nbar = d * 1440
            chunk = rows[-nbar:]
            warm_w = rows[-min(len(rows), nbar + 5 * 1440) :]
            cut = int(float(chunk[0][0]))
            sig_w = maker(warm_w)
            tr = [t for t in sim_trades(warm_w, sig_w, **SK_EVAL) if t["entry_ts"] >= cut]
            out[f"{d}d"] = stats(tr)
        return out

    top = combos[:5]
    window_eval = []
    for c in top:
        maker = make_filtered(c["rules"])
        print(f"\nre-sim {c['rules']} ...", flush=True)
        wins = year_windows(maker)
        g = all(wins[k]["pnl"] > 0 for k in ("30d", "60d", "180d", "365d"))
        print(" ", wins, "green", g, flush=True)
        window_eval.append({"rules": c["rules"], "windows": wins, "green": g, "post": c})

    window_eval.sort(
        key=lambda x: (
            x["green"],
            x["windows"]["365d"]["pnl"],
            -x["windows"]["365d"]["dd"],
            x["windows"]["365d"]["n"],
        ),
        reverse=True,
    )
    pick = window_eval[0] if window_eval else None

    # Also evaluate "classic tight" rediscovered: align1h + rng_ge5 + not_hour10 + trade_end16 + not_brk mid
    classic_rules = ["align1h", "rng_ge5", "not_hour10", "trade_end16", "not_brk_1_5_3"]
    classic_rules = [r for r in classic_rules if r in atoms]
    if classic_rules:
        print(f"\nre-sim classic {classic_rules} ...", flush=True)
        cw = year_windows(make_filtered(classic_rules))
        print(" ", cw, flush=True)
        window_eval.append(
            {
                "rules": classic_rules,
                "windows": cw,
                "green": all(cw[k]["pnl"] > 0 for k in ("30d", "60d", "180d", "365d")),
                "post": eval_pred(lambda f, rs=classic_rules: all(atoms[r](f) for r in rs), feats_sorted),
            }
        )
        window_eval.sort(
            key=lambda x: (x["green"], x["windows"]["365d"]["pnl"], -x["windows"]["365d"]["dd"]),
            reverse=True,
        )
        pick = window_eval[0]

    report = {
        "wide_setup": {
            "note": "no 1H gate, max 6 breaks/day, trade UTC8-20, cool=10, risk=1.5% for sample size",
            "n_trades": len(feats),
            "raw": base_all,
            "days": round(len(warm) / 1440, 1),
        },
        "buckets": analyses,
        "keep_traits": sorted(keep_traits, key=lambda x: -x["avg"])[:15],
        "kick_traits": sorted(kick_traits, key=lambda x: x["avg"])[:15],
        "atoms": atom_rank[:20],
        "combos": [
            {
                "rules": c["rules"],
                "train": c["train"],
                "test": c["test"],
                "all": c["all"],
                "kicked_pnl_all": c["kicked_pnl_all"],
            }
            for c in combos[:20]
        ],
        "window_eval": [
            {"rules": w["rules"], "windows": w["windows"], "green": w["green"]} for w in window_eval[:8]
        ],
        "pick": pick,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if pick:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_orb_wide_dna",
                    "live": False,
                    "source": "relaxed ORB mass sample → DNA → keep filters",
                    "sample_n": len(feats),
                    "sample_raw_pnl": base_all,
                    "keep_traits": report["keep_traits"][:8],
                    "kick_traits": report["kick_traits"][:8],
                    "pick_rules": pick["rules"],
                    "year": pick["windows"],
                    "green_30_365": pick["green"],
                    "detail": str(OUT),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print("\nPICK", pick["rules"] if pick else None, flush=True)
    if pick:
        print("365d", pick["windows"]["365d"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
