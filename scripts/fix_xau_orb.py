#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fix XAU ORB: HTF filter, reduce time-outs, side bias."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import make_orb_fast, utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
REC = ROOT / "runs" / "recommend_xau_native.json"
OUT = ROOT / "runs" / "backtest_xau_orb_fixed.json"

base.CT = 0.001


def make_orb_v2(
    candles,
    *,
    sl_pts=22.0,
    rr=1.8,
    trade_end=16,
    once_per_day=True,
    htf_filter=True,
    adx_min=18.0,
    side_mode="both",  # both | short | long | htf
    min_range=3.0,
    max_range=40.0,
    require_body=False,
):
    _o, h, l, c = base.prep(candles)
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

    bias = {}
    if htf_filter or side_mode == "htf":
        bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")

    # 1H EMA for broader trend
    keys, _o1, _h1, _l1, c1 = cmp.aggregate_ohlc(candles, 60 * 60 * 1000)
    e1f, e1s = _ema(c1, 8), _ema(c1, 21)
    h1_bias = {}
    last = "flat"
    for i, k in enumerate(keys):
        if i < 21:
            h1_bias[k] = "flat"
            continue
        last = "buy" if e1f[i] > e1s[i] else "sell"
        h1_bias[k] = last
    # map to 1m
    h1_map = {}
    cur = "flat"
    for row in candles:
        ts = int(row[0])
        b = ts // (60 * 60 * 1000) * (60 * 60 * 1000)
        if b in h1_bias:
            cur = h1_bias[b]
        h1_map[ts] = cur

    traded = set()

    def signal_fn(i, rows):
        if i < 120:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < 8 or hr >= trade_end:
            return None
        day = ts // 86400000
        if day not in day_orb:
            return None
        orb_h, orb_l = day_orb[day]
        rng = orb_h - orb_l
        if rng < min_range or rng > max_range:
            return None
        if once_per_day and day in traded:
            return None

        b15 = bias.get(ts, "flat") if bias else "both"
        b1h = h1_map.get(ts, "flat")

        entry = float(rows[i + 1][1])
        # upside break
        if c[i] > orb_h and c[i - 1] <= orb_h:
            if side_mode == "short":
                return None
            if side_mode == "htf" and b15 != "buy":
                return None
            if htf_filter and side_mode == "both":
                # only long with HTF buy (15m) AND 1h not sell
                if b15 != "buy" or b1h == "sell":
                    return None
            if require_body and c[i] < float(rows[i][1]):
                return None
            if once_per_day:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)

        # downside break
        if c[i] < orb_l and c[i - 1] >= orb_l:
            if side_mode == "long":
                return None
            if side_mode == "htf" and b15 != "sell":
                return None
            if htf_filter and side_mode == "both":
                if b15 != "sell" or b1h == "buy":
                    return None
            if require_body and c[i] > float(rows[i][1]):
                return None
            if once_per_day:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def eval_all(windows, maker, **sk):
    out = {}
    for k, r in windows.items():
        trades = sim_trades(r, maker(r), **sk)
        n = len(trades)
        pnl = sum(t["pnl"] for t in trades)
        wins = sum(1 for t in trades if t["pnl"] > 0)
        buys = [t for t in trades if t["side"] == "buy"]
        sells = [t for t in trades if t["side"] == "sell"]
        why = {}
        for t in trades:
            why[t["why"]] = why.get(t["why"], 0) + 1
        days = max(len(r) / 1440.0, 1e-9)
        out[k] = {
            "n": n,
            "pnl": round(pnl, 2),
            "per_day": round(n / days, 2),
            "win": round(wins / n * 100, 2) if n else 0,
            "buy_pnl": round(sum(t["pnl"] for t in buys), 2),
            "sell_pnl": round(sum(t["pnl"] for t in sells), 2),
            "why": why,
            "dd": None,
        }
        # quick dd
        eq = 500.0
        peak = 500.0
        dd = 0.0
        for t in trades:
            eq += t["pnl"]
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
        out[k]["dd"] = round(dd, 2)
    return out


def seg_pnl(rows, maker, **sk):
    """Isolated -90..-60, -60..-30, -30..0."""
    out = {}
    for lo, hi in [(0, 30), (30, 60), (60, 90)]:
        end_i = len(rows) - lo * 1440
        start_i = len(rows) - hi * 1440
        if start_i < 0:
            continue
        warm = rows[max(0, start_i - 2 * 1440) : end_i]
        chunk_start = int(rows[start_i][0])
        trades = [t for t in sim_trades(warm, maker(warm), **sk) if t["entry_ts"] >= chunk_start]
        out[f"-{hi}..-{lo}"] = round(sum(t["pnl"] for t in trades), 2)
    return out


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": rows[-(14 * 1440) :],
        "30d": rows[-(30 * 1440) :],
        "60d": rows[-(60 * 1440) :],
        "90d": rows[-min(len(rows), 90 * 1440) :],
    }
    sk = dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5)

    variants = [
        ("BASE", dict(htf_filter=False, side_mode="both", rr=1.8, sl_pts=22)),
        ("HTF", dict(htf_filter=True, side_mode="both", rr=1.8, sl_pts=22)),
        ("SHORT", dict(htf_filter=False, side_mode="short", rr=1.8, sl_pts=22)),
        ("HTF_SHORT", dict(htf_filter=True, side_mode="short", rr=1.8, sl_pts=22)),
        ("SIDE_HTF", dict(htf_filter=False, side_mode="htf", rr=1.8, sl_pts=22)),
        ("HTF_rr12", dict(htf_filter=True, side_mode="both", rr=1.2, sl_pts=22)),
        ("HTF_rr15", dict(htf_filter=True, side_mode="both", rr=1.5, sl_pts=22)),
        ("HTF_hold180", dict(htf_filter=True, side_mode="both", rr=1.5, sl_pts=22)),
        ("SHORT_rr15", dict(htf_filter=False, side_mode="short", rr=1.5, sl_pts=22)),
        ("SHORT_rr20", dict(htf_filter=False, side_mode="short", rr=2.0, sl_pts=22)),
        ("HTF_range", dict(htf_filter=True, side_mode="both", rr=1.5, sl_pts=22, min_range=4, max_range=25)),
        ("SIDE_HTF_rr15", dict(htf_filter=False, side_mode="htf", rr=1.5, sl_pts=22)),
    ]

    results = []
    print("fix ORB variants (r=0.03 mc=0.5)", flush=True)
    for name, kw in variants:
        hold = 180 if "hold180" in name else 360
        sk2 = dict(sk, max_hold=hold)
        maker = lambda r, kw=kw: make_orb_v2(r, trade_end=16, once_per_day=True, **kw)
        outs = eval_all(windows, maker, **sk2)
        segs = seg_pnl(rows, maker, **sk2)
        row = {"name": name, "kw": kw, "hold": hold, **outs, "segs": segs}
        row["all90"] = all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "90d"))
        row["segs_ok"] = all(v > 0 for v in segs.values())
        # key metric: 90d should not be much worse than 60d (old segment not bleeding)
        row["bleed"] = round(outs["60d"]["pnl"] - outs["90d"]["pnl"], 2)  # >0 means old 30d lost
        results.append(row)
        print(
            f"{name:14s} 14={outs['14d']['pnl']:6.1f} 30={outs['30d']['pnl']:6.1f} "
            f"60={outs['60d']['pnl']:6.1f} 90={outs['90d']['pnl']:6.1f} "
            f"bleed={row['bleed']:6.1f} segs={segs} "
            f"why90={outs['90d']['why']} buy/sell={outs['90d']['buy_pnl']:.0f}/{outs['90d']['sell_pnl']:.0f}",
            flush=True,
        )

    # refine best candidates: prefer segs_ok + all90, then max 90d, min bleed
    good = [r for r in results if r["all90"]]
    good.sort(key=lambda x: (x["segs_ok"], -abs(x["bleed"]) if x["bleed"] > 0 else 100, x["90d"]["pnl"]), reverse=True)
    # better sort: segs_ok first, then low bleed, then high 90d
    good.sort(key=lambda x: (x["segs_ok"], x["bleed"] <= 5, x["90d"]["pnl"]), reverse=True)

    print("\n=== ranked (all90) ===", flush=True)
    for r in good[:10]:
        print(
            f"{r['name']:14s} 90={r['90d']['pnl']:6.1f} bleed={r['bleed']:5.1f} "
            f"segs_ok={r['segs_ok']} segs={r['segs']} dd60={r['60d']['dd']}",
            flush=True,
        )

    best = None
    for r in good:
        if r["segs_ok"] or r["bleed"] <= 0:
            best = r
            break
    if best is None and good:
        # least bleed
        best = min(good, key=lambda x: (x["bleed"], -x["90d"]["pnl"]))

    report = {"variants": results, "best": best}
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        rec = {
            "name": "xau_london_orb_v2_500",
            "inst_id": "XAU-USDT-SWAP",
            "equity0": 500.0,
            "live": False,
            "strategy": "london_orb_v2",
            "fix": {
                "problem": "days-90..-60 gold -8.4%: long ORB lost; 50% time-exits; edge was short-side",
                "changes": best["kw"],
                "hold": best["hold"],
            },
            "params": {
                **best["kw"],
                "max_hold": best["hold"],
                "cool": 45,
                "trade_end_utc": 16,
                "once_per_day": True,
                "orb_utc": [7, 8],
                "risk_frac": 0.03,
                "margin_cap": 0.5,
                "lever": 10,
                "fee": 0.0002,
                "ctVal": 0.001,
            },
            "backtest": {k: best[k] for k in ("14d", "30d", "60d", "90d")},
            "segments": best["segs"],
            "bleed_60_minus_90": best["bleed"],
        }
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\nRECOMMEND", best["name"], "bleed", best["bleed"], "segs", best["segs"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
