#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU ORB v3: daily/4H adaptive side + earlier TP to cut time-outs."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from fix_xau_orb import eval_all, seg_pnl  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
REC = ROOT / "runs" / "recommend_xau_native.json"
OUT = ROOT / "runs" / "backtest_xau_orb_v3.json"
base.CT = 0.001


def tf_bias_map(candles, tf_min, fast=8, slow=21):
    keys, _o, _h, _l, c = cmp.aggregate_ohlc(candles, tf_min * 60 * 1000)
    ef, es = _ema(c, fast), _ema(c, slow)
    bucket = {}
    last = "flat"
    for i, k in enumerate(keys):
        if i < slow:
            bucket[k] = "flat"
            continue
        last = "buy" if ef[i] > es[i] else "sell"
        bucket[k] = last
    out = {}
    cur = "flat"
    tf_ms = tf_min * 60 * 1000
    for row in candles:
        ts = int(row[0])
        b = ts // tf_ms * tf_ms
        if b in bucket:
            cur = bucket[b]
        out[ts] = cur
    return out


def make_orb_v3(
    candles,
    *,
    sl_pts=22.0,
    rr=1.5,
    trade_end=16,
    once_per_day=True,
    side_tf=240,  # minutes: 60/240/1440
    require_tf=True,
    min_range=3.0,
    max_range=35.0,
    skip_after_big_day=False,
    big_day_pts=80.0,
):
    _o, h, l, c = base.prep(candles)
    day_orb = {}
    day_range = {}  # previous full day range
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if 7 <= hr < 8:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))
        # full day hi/lo
        if day not in day_range:
            day_range[day] = [float(row[2]), float(row[3])]
        else:
            day_range[day][0] = max(day_range[day][0], float(row[2]))
            day_range[day][1] = min(day_range[day][1], float(row[3]))

    bias = tf_bias_map(candles, side_tf) if require_tf else {}
    traded = set()

    def signal_fn(i, rows):
        if i < 200:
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
        if skip_after_big_day:
            prev = day_range.get(day - 1)
            if prev and (prev[0] - prev[1]) >= big_day_pts:
                return None

        trend = bias.get(ts, "flat") if require_tf else "both"
        entry = float(rows[i + 1][1])

        if c[i] > orb_h and c[i - 1] <= orb_h:
            if require_tf and trend != "buy":
                return None
            if once_per_day:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < orb_l and c[i - 1] >= orb_l:
            if require_tf and trend != "sell":
                return None
            if once_per_day:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": rows[-(14 * 1440) :],
        "30d": rows[-(30 * 1440) :],
        "60d": rows[-(60 * 1440) :],
        "90d": rows[-min(len(rows), 90 * 1440) :],
    }
    sk = dict(max_hold=300, cool=45, risk_frac=0.03, margin_cap=0.5)

    grid = []
    for side_tf in (60, 240, 1440):
        for rr in (1.2, 1.5, 1.8, 2.2):
            for sl in (18, 22, 28):
                for hold in (240, 300, 360):
                    for skip in (False, True):
                        grid.append(dict(side_tf=side_tf, rr=rr, sl_pts=sl, hold=hold, skip=skip))

    # also no-tf baseline with lower rr
    for rr in (1.2, 1.5):
        for sl in (22, 28):
            grid.append(dict(side_tf=0, rr=rr, sl_pts=sl, hold=300, skip=False, require_tf=False))

    print("v3 grid", len(grid), flush=True)
    hits = []
    for i, g in enumerate(grid, 1):
        require_tf = g.get("require_tf", True)
        side_tf = g["side_tf"] or 240
        kw = dict(
            sl_pts=float(g["sl_pts"]),
            rr=float(g["rr"]),
            side_tf=side_tf,
            require_tf=require_tf,
            skip_after_big_day=g["skip"],
        )
        maker = lambda r, kw=kw: make_orb_v3(r, **kw)
        sk2 = dict(sk, max_hold=g["hold"])
        try:
            outs = eval_all(windows, maker, **sk2)
            segs = seg_pnl(rows, maker, **sk2)
        except Exception:
            continue
        if i % 50 == 0:
            print(f"... {i}/{len(grid)} hits={len(hits)}", flush=True)
        if not (outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0 and outs["60d"]["pnl"] > 0 and outs["90d"]["pnl"] > 0):
            continue
        bleed = round(outs["60d"]["pnl"] - outs["90d"]["pnl"], 2)
        segs_ok = all(v > 0 for v in segs.values())
        # prefer: segs_ok, low bleed, high 90d, low time%
        why = outs["90d"]["why"]
        n = outs["90d"]["n"] or 1
        time_pct = why.get("time", 0) / n * 100
        row = {
            "name": f"tf{g['side_tf']}_rr{g['rr']}_sl{g['sl_pts']}_h{g['hold']}_skip{int(g['skip'])}_rtf{int(require_tf)}",
            "kw": kw,
            "hold": g["hold"],
            **outs,
            "segs": segs,
            "bleed": bleed,
            "segs_ok": segs_ok,
            "time_pct": round(time_pct, 1),
            "score": round(
                outs["90d"]["pnl"]
                + outs["60d"]["pnl"] * 0.5
                + (40 if segs_ok else 0)
                - max(0, bleed) * 2
                - time_pct * 0.3,
                2,
            ),
        }
        hits.append(row)

    hits.sort(key=lambda x: x["score"], reverse=True)
    segs_ok_list = [h for h in hits if h["segs_ok"]]
    print(f"\nALL90={len(hits)} segs_ok={len(segs_ok_list)}", flush=True)
    print("\n=== segs_ok ===", flush=True)
    for r in segs_ok_list[:15]:
        print(
            f"{r['name']:40s} 14={r['14d']['pnl']:6.1f} 30={r['30d']['pnl']:6.1f} "
            f"60={r['60d']['pnl']:6.1f} 90={r['90d']['pnl']:6.1f} bleed={r['bleed']:5.1f} "
            f"time%={r['time_pct']:4.1f} segs={r['segs']}",
            flush=True,
        )
    print("\n=== top score ===", flush=True)
    for r in hits[:15]:
        print(
            f"{r['name']:40s} 14={r['14d']['pnl']:6.1f} 30={r['30d']['pnl']:6.1f} "
            f"60={r['60d']['pnl']:6.1f} 90={r['90d']['pnl']:6.1f} bleed={r['bleed']:5.1f} "
            f"segs_ok={r['segs_ok']} segs={r['segs']} time%={r['time_pct']}",
            flush=True,
        )

    best = segs_ok_list[0] if segs_ok_list else (hits[0] if hits else None)
    # also pick least bleed among all90 with 90d>80
    stable = [h for h in hits if h["bleed"] <= 5 and h["90d"]["pnl"] >= 60]
    stable.sort(key=lambda x: (x["segs_ok"], x["90d"]["pnl"]), reverse=True)

    report = {
        "n_all90": len(hits),
        "n_segs_ok": len(segs_ok_list),
        "segs_ok": segs_ok_list[:20],
        "top": hits[:20],
        "stable": stable[:10],
        "best": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        rec = {
            "name": "xau_london_orb_v3_500",
            "inst_id": "XAU-USDT-SWAP",
            "equity0": 500.0,
            "live": False,
            "diagnosis": {
                "data_days": round(len(rows) / 1440, 1),
                "issue": "60d>+90d because -90..-60 crash: longs lost; edge regime-dependent; ~45% time exits",
                "fix": "trade only with higher-TF EMA direction; tune RR/hold to cut timeouts",
            },
            "strategy": "london_orb_htf",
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
            "time_exit_pct_90d": best["time_pct"],
            "stable_alt": stable[0] if stable and stable[0]["name"] != best["name"] else None,
        }
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\nRECOMMEND", best["name"], "segs", best["segs"], "bleed", best["bleed"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
