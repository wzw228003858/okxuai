#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Win/loss DNA for XAU ORB v3: keep winning traits, kick losing ones."""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import make_orb_v3, tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "analyze_xau_orb_trade_dna.json"
REC = ROOT / "runs" / "recommend_xau_orb_dna.json"
base.CT = 0.001

SL, RR = 22.0, 1.2
SK = dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5, equity0=500.0)


def atr_series(h, l, c, n=14):
    out = [0.0] * len(c)
    trs = [0.0] * len(c)
    for i in range(1, len(c)):
        trs[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s = 0.0
    for i in range(1, len(c)):
        if i <= n:
            s += trs[i]
            out[i] = s / i if i else 0
        else:
            out[i] = (out[i - 1] * (n - 1) + trs[i]) / n
    return out


def build_context(candles):
    _o, h, l, c = base.prep(candles)
    atr1 = atr_series(h, l, c, 14)
    # 15m ATR approx via resample
    keys, o15, h15, l15, c15 = cmp.aggregate_ohlc(candles, 15 * 60 * 1000)
    atr15_b = atr_series(h15, l15, c15, 14)
    atr15_map = {}
    cur = 0.0
    tf = 15 * 60 * 1000
    for i, k in enumerate(keys):
        cur = atr15_b[i]
        atr15_map[k] = cur
    atr15 = []
    last = 1.0
    for row in candles:
        b = int(row[0]) // tf * tf
        if b in atr15_map:
            last = atr15_map[b]
        atr15.append(last)

    bias60 = tf_bias_map(candles, 60)
    # ema gap on 1H
    k60, _o60, _h60, _l60, c60 = cmp.aggregate_ohlc(candles, 60 * 60 * 1000)
    ef, es = _ema(c60, 8), _ema(c60, 21)
    gap_map = {}
    for i, k in enumerate(k60):
        if c60[i]:
            gap_map[k] = (ef[i] - es[i]) / c60[i] * 10000  # bps of price
        else:
            gap_map[k] = 0.0
    gap60 = []
    lastg = 0.0
    tf60 = 60 * 60 * 1000
    for row in candles:
        b = int(row[0]) // tf60 * tf60
        if b in gap_map:
            lastg = gap_map[b]
        gap60.append(lastg)

    day_orb = {}
    day_hl = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if 7 <= hr < 8:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))
        if day not in day_hl:
            day_hl[day] = [float(row[2]), float(row[3])]
        else:
            day_hl[day][0] = max(day_hl[day][0], float(row[2]))
            day_hl[day][1] = min(day_hl[day][1], float(row[3]))

    # index by ts
    ts_to_i = {int(r[0]): i for i, r in enumerate(candles)}
    return {
        "h": h,
        "l": l,
        "c": c,
        "atr1": atr1,
        "atr15": atr15,
        "bias60": bias60,
        "gap60": gap60,
        "day_orb": day_orb,
        "day_hl": day_hl,
        "ts_to_i": ts_to_i,
    }


def enrich(trades, candles, ctx):
    out = []
    for t in trades:
        ts = t["entry_ts"]
        i = ctx["ts_to_i"].get(ts)
        if i is None:
            # nearest
            continue
        day = ts // 86400000
        orb = ctx["day_orb"].get(day)
        if not orb or orb[0] == float("-inf"):
            continue
        orb_h, orb_l = orb
        rng = orb_h - orb_l
        hr = utc_hour(ts)
        # weekday: 0=Mon UTC (unix day)
        # 1970-01-01 was Thu; day%7: 0=Thu → map
        wd = (day + 4) % 7  # 0=Mon ... 6=Sun
        prev = ctx["day_hl"].get(day - 1)
        prev_rng = (prev[0] - prev[1]) if prev else None
        side = t["side"]
        if side == "buy":
            brk = float(ctx["c"][i]) - orb_h
            gap_signed = ctx["gap60"][i]
        else:
            brk = orb_l - float(ctx["c"][i])
            gap_signed = -ctx["gap60"][i]
        feat = {
            **t,
            "orb_rng": round(rng, 3),
            "hour": hr,
            "mins_from_8": (hr - 8) * 60 + ((ts // 1000) % 3600) // 60,
            "weekday": wd,
            "atr1": round(ctx["atr1"][i], 4),
            "atr15": round(ctx["atr15"][i], 4),
            "brk_pts": round(brk, 3),
            "gap60_bps": round(gap_signed, 3),
            "prev_day_rng": round(prev_rng, 2) if prev_rng is not None else None,
            "orb_vs_atr15": round(rng / max(ctx["atr15"][i], 1e-6), 3),
            "px": round(float(t["entry"]), 2),
            "win": t["pnl"] > 0,
        }
        out.append(feat)
    return out


def summarize(feats, key, bins=None):
    """Return win-rate / avg pnl by bucket."""
    buckets = defaultdict(list)
    for f in feats:
        v = f.get(key)
        if v is None:
            continue
        if bins is None:
            buckets[v].append(f)
        else:
            placed = False
            for lo, hi, lab in bins:
                if lo <= v < hi:
                    buckets[lab].append(f)
                    placed = True
                    break
            if not placed:
                buckets["other"].append(f)
    rows = []
    for lab, xs in sorted(buckets.items(), key=lambda x: str(x[0])):
        n = len(xs)
        if n < 5:
            continue
        wr = sum(1 for x in xs if x["win"]) / n * 100
        pnl = sum(x["pnl"] for x in xs)
        avg = pnl / n
        rows.append({"bucket": lab, "n": n, "wr": round(wr, 1), "pnl": round(pnl, 1), "avg": round(avg, 2)})
    return rows


def compare_means(feats):
    wins = [f for f in feats if f["win"]]
    losses = [f for f in feats if not f["win"]]
    keys = ["orb_rng", "atr15", "brk_pts", "gap60_bps", "prev_day_rng", "orb_vs_atr15", "mins_from_8", "held"]
    out = {}
    for k in keys:
        wv = [f[k] for f in wins if f.get(k) is not None]
        lv = [f[k] for f in losses if f.get(k) is not None]
        if len(wv) < 10 or len(lv) < 10:
            continue
        out[k] = {
            "win_mean": round(mean(wv), 3),
            "win_med": round(median(wv), 3),
            "loss_mean": round(mean(lv), 3),
            "loss_med": round(median(lv), 3),
            "delta_mean": round(mean(wv) - mean(lv), 3),
        }
    return out


def apply_filter(feats, pred):
    kept = [f for f in feats if pred(f)]
    kicked = [f for f in feats if not pred(f)]
    return kept, kicked


def stats(xs, equity0=500.0):
    if not xs:
        return {"n": 0, "pnl": 0, "wr": 0, "dd": 0, "avg": 0}
    eq = equity0
    peak = eq
    dd = 0.0
    # chronological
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
        "kicked_pnl": None,
    }


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    # use last 365d with a bit of warmup
    need = 365 * 1440 + 5 * 1440
    warm = rows[-min(len(rows), need) :]
    cut_ts = int(warm[-365 * 1440][0]) if len(warm) >= 365 * 1440 else int(warm[0][0])
    print(f"bars={len(warm)} days≈{len(warm)/1440:.1f}", flush=True)

    sig = make_orb_v3(
        warm,
        sl_pts=SL,
        rr=RR,
        trade_end=16,
        once_per_day=True,
        side_tf=60,
        require_tf=True,
        min_range=3.0,
        max_range=35.0,
    )
    trades = sim_trades(warm, sig, **SK)
    trades = [t for t in trades if t["entry_ts"] >= cut_ts]
    print(f"raw trades={len(trades)} pnl={sum(t['pnl'] for t in trades):.1f}", flush=True)

    ctx = build_context(warm)
    feats = enrich(trades, warm, ctx)
    print(f"enriched={len(feats)}", flush=True)

    base_s = stats(feats)
    means = compare_means(feats)

    # bucket analyses
    analyses = {
        "orb_rng": summarize(
            feats,
            "orb_rng",
            [(0, 5, "rng<5"), (5, 8, "5-8"), (8, 12, "8-12"), (12, 18, "12-18"), (18, 25, "18-25"), (25, 99, "rng>=25")],
        ),
        "hour": summarize(feats, "hour"),
        "weekday": summarize(feats, "weekday"),
        "atr15": summarize(
            feats,
            "atr15",
            [(0, 1.5, "atr<1.5"), (1.5, 2.5, "1.5-2.5"), (2.5, 3.5, "2.5-3.5"), (3.5, 5, "3.5-5"), (5, 99, "atr>=5")],
        ),
        "brk_pts": summarize(
            feats,
            "brk_pts",
            [(-99, 0, "brk<0"), (0, 0.5, "0-0.5"), (0.5, 1.5, "0.5-1.5"), (1.5, 3, "1.5-3"), (3, 99, "brk>=3")],
        ),
        "gap60_bps": summarize(
            feats,
            "gap60_bps",
            [(-999, 0, "gap<=0"), (0, 5, "0-5"), (5, 15, "5-15"), (15, 30, "15-30"), (30, 999, "gap>=30")],
        ),
        "prev_day_rng": summarize(
            feats,
            "prev_day_rng",
            [(0, 20, "prev<20"), (20, 40, "20-40"), (40, 60, "40-60"), (60, 100, "60-100"), (100, 999, "prev>=100")],
        ),
        "orb_vs_atr15": summarize(
            feats,
            "orb_vs_atr15",
            [(0, 2, "orb/atr<2"), (2, 4, "2-4"), (4, 6, "4-6"), (6, 10, "6-10"), (10, 99, ">=10")],
        ),
        "mins_from_8": summarize(
            feats,
            "mins_from_8",
            [(0, 30, "first30m"), (30, 90, "30-90m"), (90, 180, "90-180m"), (180, 480, "after180m")],
        ),
        "side": summarize(feats, "side"),
        "why": summarize(feats, "why"),
    }

    print("\n=== win vs loss means ===", flush=True)
    for k, v in means.items():
        print(f"  {k}: win_med={v['win_med']} loss_med={v['loss_med']} Δmean={v['delta_mean']}", flush=True)

    print("\n=== buckets (pnl/wr) ===", flush=True)
    for name, rows in analyses.items():
        print(f"\n-- {name} --", flush=True)
        for r in rows:
            print(f"  {r['bucket']}: n={r['n']} wr={r['wr']}% pnl={r['pnl']} avg={r['avg']}", flush=True)

    # Candidate kick rules from DNA (kick if true = bad)
    # We'll score each rule: kicked trades' total pnl (want kicked pnl negative = good kick)
    # and kept stats vs baseline
    candidates = []

    def add(name, pred, note=""):
        kept, kicked = apply_filter(feats, pred)
        sk = stats(kept)
        kick_pnl = round(sum(t["pnl"] for t in kicked), 1)
        # half-split robustness
        mid = sorted(feats, key=lambda t: t["entry_ts"])
        half = len(mid) // 2
        first, second = mid[:half], mid[half:]
        k1 = [t for t in first if pred(t)]
        k2 = [t for t in second if pred(t)]
        s1, s2 = stats(k1), stats(k2)
        score = sk["pnl"] - base_s["pnl"]  # improvement
        # prefer: keep pnl up, dd down, kicked pnl < 0
        candidates.append(
            {
                "name": name,
                "note": note,
                "base": base_s,
                "kept": sk,
                "kicked_n": len(kicked),
                "kicked_pnl": kick_pnl,
                "delta_pnl": round(sk["pnl"] - base_s["pnl"], 1),
                "delta_dd": round(sk["dd"] - base_s["dd"], 1),
                "half1_pnl": s1["pnl"],
                "half2_pnl": s2["pnl"],
                "both_halves_green": s1["pnl"] > 0 and s2["pnl"] > 0,
                "score": round(score - max(0, sk["dd"] - base_s["dd"]) * 2 + (5 if kick_pnl < 0 else -10), 2),
            }
        )

    # DNA-driven kicks
    add("kick_rng_ge25", lambda f: f["orb_rng"] < 25, "踢掉过宽 ORB 区间")
    add("kick_rng_lt5", lambda f: f["orb_rng"] >= 5, "踢掉过窄区间")
    add("kick_rng_outside_5_18", lambda f: 5 <= f["orb_rng"] < 18, "只保留区间 5-18")
    add("kick_atr15_ge5", lambda f: f["atr15"] < 5, "踢高波动")
    add("kick_atr15_lt1_5", lambda f: f["atr15"] >= 1.5, "踢极低波动")
    add("kick_brk_ge3", lambda f: f["brk_pts"] < 3, "踢追涨杀跌过猛")
    add("kick_gap_le0", lambda f: f["gap60_bps"] > 0, "踢 1H 趋势力度<=0（反向弱）")
    add("kick_gap_lt5", lambda f: f["gap60_bps"] >= 5, "要求 1H 趋势力度>=5bps")
    add("kick_prev_ge100", lambda f: (f["prev_day_rng"] is None) or f["prev_day_rng"] < 100, "踢前日大波动后")
    add("kick_prev_ge60", lambda f: (f["prev_day_rng"] is None) or f["prev_day_rng"] < 60, "踢前日>=60pt")
    add("kick_after180m", lambda f: f["mins_from_8"] < 180, "只做开盘后3小时内")
    add("kick_first30m", lambda f: f["mins_from_8"] >= 30, "跳过开盘后30分钟")
    add("kick_weekend_edge", lambda f: f["weekday"] not in (0, 4), "踢周一/周五（若亏）")
    add("keep_tue_wed_thu", lambda f: f["weekday"] in (1, 2, 3), "只做周二三四五")
    add("kick_orb_atr_ge10", lambda f: f["orb_vs_atr15"] < 10, "踢 orb/atr 过大")
    add("kick_orb_atr_lt2", lambda f: f["orb_vs_atr15"] >= 2, "踢 orb/atr 过小")
    # DNA from buckets
    add("kick_hour10", lambda f: f["hour"] != 10, "踢 UTC10（样本极差）")
    add("kick_hour_8_9_10", lambda f: f["hour"] not in (8, 9, 10), "只做 UTC11-14")
    add("kick_mins_90_180", lambda f: not (90 <= f["mins_from_8"] < 180), "踢开盘后90-180分钟")
    add("kick_friday", lambda f: f["weekday"] != 4, "踢周五")
    add("kick_brk_1_5_3", lambda f: not (1.5 <= f["brk_pts"] < 3), "踢突破幅度1.5-3")
    add("kick_gap_5_15", lambda f: not (5 <= f["gap60_bps"] < 15), "踢中等偏弱趋势带")
    add(
        "combo_kick_rng5_hour10",
        lambda f: (f["orb_rng"] >= 5) and (f["hour"] != 10),
        "踢窄区间+踢UTC10",
    )
    add(
        "combo_kick_rng5_h10_brk15_3",
        lambda f: (f["orb_rng"] >= 5) and (f["hour"] != 10) and not (1.5 <= f["brk_pts"] < 3),
        "踢窄区间+UTC10+中等追价",
    )
    add(
        "combo_kick_rng5_h10_m90",
        lambda f: (f["orb_rng"] >= 5) and (f["hour"] != 10) and not (90 <= f["mins_from_8"] < 180),
        "踢窄区间+UTC10+90-180分",
    )
    add(
        "combo_rng5_18_brklt3_prevlt60",
        lambda f: (5 <= f["orb_rng"] < 18) and (f["brk_pts"] < 3) and ((f["prev_day_rng"] or 0) < 60),
        "区间适中+不追突破+非大波动后",
    )
    add(
        "combo_gap5_rng5_18_atrlt5",
        lambda f: (f["gap60_bps"] >= 5) and (5 <= f["orb_rng"] < 18) and (f["atr15"] < 5),
        "趋势够强+区间适中+非极端波动",
    )
    add(
        "combo_early_rng_brk",
        lambda f: (f["mins_from_8"] < 180) and (5 <= f["orb_rng"] < 18) and (f["brk_pts"] < 3),
        "前3小时+适中区间+不追价",
    )

    candidates.sort(key=lambda x: (x["both_halves_green"], x["delta_pnl"] - max(0, x["delta_dd"]) * 3, x["score"]), reverse=True)

    print("\n=== filter candidates (top) ===", flush=True)
    for c in candidates[:15]:
        print(
            f"  {c['name']}: Δpnl={c['delta_pnl']:+.1f} Δdd={c['delta_dd']:+.1f} "
            f"kept={c['kept']['n']}/{base_s['n']} kick_pnl={c['kicked_pnl']} "
            f"half={c['half1_pnl']}/{c['half2_pnl']} both={c['both_halves_green']}",
            flush=True,
        )

    # also evaluate window green for best few by re-sim with filter in signal
    best = [c for c in candidates if c["both_halves_green"] and c["delta_pnl"] > 0 and c["delta_dd"] <= 2][:5]
    if not best:
        best = [c for c in candidates if c["delta_pnl"] > 0][:5]

    # Build predicate map for re-sim
    pred_map = {
        "kick_rng_ge25": lambda f: f["orb_rng"] < 25,
        "kick_rng_lt5": lambda f: f["orb_rng"] >= 5,
        "kick_rng_outside_5_18": lambda f: 5 <= f["orb_rng"] < 18,
        "kick_atr15_ge5": lambda f: f["atr15"] < 5,
        "kick_atr15_lt1_5": lambda f: f["atr15"] >= 1.5,
        "kick_brk_ge3": lambda f: f["brk_pts"] < 3,
        "kick_gap_le0": lambda f: f["gap60_bps"] > 0,
        "kick_gap_lt5": lambda f: f["gap60_bps"] >= 5,
        "kick_prev_ge100": lambda f: (f["prev_day_rng"] is None) or f["prev_day_rng"] < 100,
        "kick_prev_ge60": lambda f: (f["prev_day_rng"] is None) or f["prev_day_rng"] < 60,
        "kick_after180m": lambda f: f["mins_from_8"] < 180,
        "kick_first30m": lambda f: f["mins_from_8"] >= 30,
        "kick_weekend_edge": lambda f: f["weekday"] not in (0, 4),
        "keep_tue_wed_thu": lambda f: f["weekday"] in (1, 2, 3),
        "kick_orb_atr_ge10": lambda f: f["orb_vs_atr15"] < 10,
        "kick_orb_atr_lt2": lambda f: f["orb_vs_atr15"] >= 2,
        "combo_rng5_18_brklt3_prevlt60": lambda f: (5 <= f["orb_rng"] < 18)
        and (f["brk_pts"] < 3)
        and ((f["prev_day_rng"] or 0) < 60),
        "combo_gap5_rng5_18_atrlt5": lambda f: (f["gap60_bps"] >= 5)
        and (5 <= f["orb_rng"] < 18)
        and (f["atr15"] < 5),
        "combo_early_rng_brk": lambda f: (f["mins_from_8"] < 180)
        and (5 <= f["orb_rng"] < 18)
        and (f["brk_pts"] < 3),
    }

    # Window check on already-enriched 365d trades (slice by entry_ts)
    end_ts = max(f["entry_ts"] for f in feats) if feats else 0

    def window_from_feats(days, pred):
        cut = end_ts - days * 86400000
        fe = [f for f in feats if f["entry_ts"] >= cut]
        kept = [f for f in fe if pred(f)]
        return stats(kept), stats(fe)

    # extend pred_map with new rules
    pred_map.update(
        {
            "kick_hour10": lambda f: f["hour"] != 10,
            "kick_hour_8_9_10": lambda f: f["hour"] not in (8, 9, 10),
            "kick_mins_90_180": lambda f: not (90 <= f["mins_from_8"] < 180),
            "kick_friday": lambda f: f["weekday"] != 4,
            "kick_brk_1_5_3": lambda f: not (1.5 <= f["brk_pts"] < 3),
            "kick_gap_5_15": lambda f: not (5 <= f["gap60_bps"] < 15),
            "combo_kick_rng5_hour10": lambda f: (f["orb_rng"] >= 5) and (f["hour"] != 10),
            "combo_kick_rng5_h10_brk15_3": lambda f: (f["orb_rng"] >= 5)
            and (f["hour"] != 10)
            and not (1.5 <= f["brk_pts"] < 3),
            "combo_kick_rng5_h10_m90": lambda f: (f["orb_rng"] >= 5)
            and (f["hour"] != 10)
            and not (90 <= f["mins_from_8"] < 180),
        }
    )

    # re-pick best after new candidates already in list — refresh top
    best = [c for c in candidates if c["both_halves_green"] and c["delta_pnl"] > 0][:8]
    if not best:
        best = candidates[:8]

    window_eval = {}
    for c in best[:8]:
        pred = pred_map.get(c["name"])
        if pred is None:
            continue
        we = {}
        green = True
        for d in (14, 30, 60, 180, 365):
            kept_s, raw_s = window_from_feats(d, pred)
            we[f"{d}d"] = {"kept": kept_s, "raw": raw_s}
            if kept_s["pnl"] <= 0:
                green = False
        c["windows"] = we
        c["g365_windows"] = green
        window_eval[c["name"]] = c
        print(
            f"\nWINDOW {c['name']} g={green} "
            + " ".join(f"{d}d={we[f'{d}d']['kept']['pnl']}" for d in (14, 30, 60, 180, 365)),
            flush=True,
        )

    # pick recommend
    ranked = sorted(
        window_eval.values(),
        key=lambda x: (
            x.get("g365_windows", False),
            x["delta_pnl"] > 0,
            -x["delta_dd"] if x["delta_dd"] < 0 else -x["delta_dd"] * 0.2,
            x["delta_pnl"],
        ),
        reverse=True,
    )
    pick = ranked[0] if ranked else candidates[0]

    # Plain-language DNA
    keep_traits = []
    kick_traits = []
    for name, rows_ in analyses.items():
        if not rows_:
            continue
        # best / worst by avg
        good = max(rows_, key=lambda r: r["avg"])
        bad = min(rows_, key=lambda r: r["avg"])
        if good["avg"] > 0 and good["n"] >= 15:
            keep_traits.append({"feature": name, "bucket": good["bucket"], "avg": good["avg"], "wr": good["wr"], "n": good["n"]})
        if bad["avg"] < 0 and bad["n"] >= 10:
            kick_traits.append({"feature": name, "bucket": bad["bucket"], "avg": bad["avg"], "wr": bad["wr"], "n": bad["n"]})

    report = {
        "baseline": base_s,
        "means_win_vs_loss": means,
        "buckets": analyses,
        "keep_traits_top": sorted(keep_traits, key=lambda x: -x["avg"])[:12],
        "kick_traits_top": sorted(kick_traits, key=lambda x: x["avg"])[:12],
        "filters": candidates[:25],
        "window_eval": {k: {"g365_windows": v.get("g365_windows"), "delta_pnl": v["delta_pnl"], "delta_dd": v["delta_dd"], "windows": v.get("windows")} for k, v in window_eval.items()},
        "pick": pick,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    REC.write_text(
        json.dumps(
            {
                "name": "xau_orb_v3_dna_filter",
                "live": False,
                "base_strategy": "london_orb_1h_filter",
                "base_params": {"sl_pts": SL, "rr": RR, "side_tf": 60, "risk_frac": 0.03},
                "pick_filter": pick["name"],
                "pick_note": pick.get("note"),
                "baseline_365": base_s,
                "with_filter": pick.get("kept"),
                "delta_pnl": pick.get("delta_pnl"),
                "delta_dd": pick.get("delta_dd"),
                "g365_windows": pick.get("g365_windows"),
                "keep_traits": report["keep_traits_top"][:8],
                "kick_traits": report["kick_traits_top"][:8],
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\nPICK", pick["name"], pick.get("note"), "Δpnl", pick.get("delta_pnl"), "Δdd", pick.get("delta_dd"), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
