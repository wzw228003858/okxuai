#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Amplify XAU ORB: higher risk, multi-trade, session stack, trail."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import make_orb_fast  # noqa: E402
import search_xau_native as base  # noqa: E402
import search_xau_wide as w  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb_amplify.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

EQ = 500.0
base.CT = 0.001


def windows_of(rows):
    return {
        "14d": rows[-(14 * 1440) :],
        "30d": rows[-(30 * 1440) :],
        "60d": rows[-(60 * 1440) :],
        "90d": rows[-min(len(rows), 90 * 1440) :],
    }


def eval_sig(windows, maker, **skw):
    out = {}
    for k, r in windows.items():
        out[k] = base.sim(r, signal_fn=maker(r), **skw)
    return out


def make_orb_trail(candles, *, sl_pts, rr, trail_atr15=False, trade_end=16, once=True):
    """ORB with optional trail after 1R."""
    # reuse orb for entry; trail handled via large TP + trail stop in sim
    # trail distance = sl_pts (classic)
    _o, _h, _l, c = base.prep(candles)
    day_orb = {}
    for row in candles:
        ts = int(row[0])
        hr = (ts // 1000) % 86400 // 3600
        day = ts // 86400000
        if 7 <= hr < 8:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))
    traded = set()

    def signal_fn(i, rows):
        if i < 120:
            return None
        ts = int(rows[i][0])
        hr = (ts // 1000) % 86400 // 3600
        if hr < 8 or hr >= trade_end:
            return None
        day = ts // 86400000
        if day not in day_orb:
            return None
        orb_h, orb_l = day_orb[day]
        if orb_h - orb_l < 2:
            return None
        if once and day in traded:
            return None
        entry = float(rows[i + 1][1])
        if c[i] > orb_h and c[i - 1] <= orb_h:
            if once:
                traded.add(day)
            sl = entry - sl_pts
            tp = entry + sl_pts * rr * 4  # room for trail
            return ("buy", entry, sl, tp, entry - sl_pts)
        if c[i] < orb_l and c[i - 1] >= orb_l:
            if once:
                traded.add(day)
            sl = entry + sl_pts
            tp = entry - sl_pts * rr * 4
            return ("sell", entry, sl, tp, entry + sl_pts)
        return None

    return signal_fn


def make_stack(candles, *, orb_kw, pb_kw):
    """ORB + NY long pullback — first signal wins (sim is single-pos)."""
    orb = make_orb_fast(candles, **orb_kw)
    pb = w.make_htf_pullback(candles, **pb_kw)

    def signal_fn(i, rows):
        a = orb(i, rows)
        if a:
            return a
        return pb(i, rows)

    return signal_fn


def score(outs):
    return round(
        outs["14d"]["pnl"]
        + outs["30d"]["pnl"]
        + outs["60d"]["pnl"]
        + (0.7 * outs["90d"]["pnl"] if outs["90d"]["pnl"] > 0 else 0.1 * outs["90d"]["pnl"]),
        2,
    )


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = windows_of(rows)
    print("XAU ORB amplify sweep", flush=True)

    configs = []

    # 1) risk scale on best ORB once/day
    for risk in (0.012, 0.02, 0.03, 0.04, 0.05, 0.06):
        for rr in (1.8, 2.2, 2.5, 3.0):
            for sl in (20, 22, 25):
                configs.append(
                    (
                        f"orb_once_sl{sl}_rr{rr}_r{risk}",
                        lambda r, sl=sl, rr=rr: make_orb_fast(
                            r, sl_pts=sl, rr=rr, trade_end=16, once_per_day=True
                        ),
                        dict(max_hold=360, cool=45, risk_frac=risk, margin_cap=0.35),
                    )
                )

    # 2) multi-trade (no once) + higher risk
    for risk in (0.02, 0.03, 0.04):
        for rr in (1.8, 2.0, 2.5):
            for sl in (22, 25):
                for te in (16, 18):
                    configs.append(
                        (
                            f"orb_multi_sl{sl}_rr{rr}_te{te}_r{risk}",
                            lambda r, sl=sl, rr=rr, te=te: make_orb_fast(
                                r, sl_pts=sl, rr=rr, trade_end=te, once_per_day=False
                            ),
                            dict(max_hold=360, cool=20, risk_frac=risk, margin_cap=0.35),
                        )
                    )

    # 3) trail once
    for risk in (0.02, 0.03, 0.04):
        for sl in (22, 25, 28):
            configs.append(
                (
                    f"orb_trail_sl{sl}_r{risk}",
                    lambda r, sl=sl: make_orb_trail(r, sl_pts=sl, rr=2.0, once=True),
                    dict(max_hold=480, cool=45, risk_frac=risk, margin_cap=0.35),
                )
            )

    # 4) stack ORB once + NY long pullback
    for risk in (0.015, 0.025, 0.035):
        for orb_sl, orb_rr in ((22, 1.8), (22, 2.5), (25, 1.8)):
            for pb_sl, pb_rr in ((25, 2.8), (22, 2.5)):
                configs.append(
                    (
                        f"stack_o{orb_sl}/{orb_rr}_p{pb_sl}/{pb_rr}_r{risk}",
                        lambda r, orb_sl=orb_sl, orb_rr=orb_rr, pb_sl=pb_sl, pb_rr=pb_rr: make_stack(
                            r,
                            orb_kw=dict(
                                sl_pts=orb_sl,
                                rr=orb_rr,
                                trade_end=16,
                                once_per_day=True,
                            ),
                            pb_kw=dict(
                                sl_pts=pb_sl,
                                rr=pb_rr,
                                adx_min=22,
                                hours=(12, 21),
                                long_only=True,
                            ),
                        ),
                        dict(max_hold=360, cool=30, risk_frac=risk, margin_cap=0.35),
                    )
                )

    print("configs", len(configs), flush=True)
    hits60, hits90, top = [], [], []

    for i, (name, maker, skw) in enumerate(configs, 1):
        try:
            outs = eval_sig(windows, maker, **skw)
        except Exception:
            continue
        if outs["30d"]["n"] < 5:
            continue
        row = {"name": name, "sim_kw": skw, **outs, "score": score(outs)}
        row["all60"] = outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0 and outs["60d"]["pnl"] > 0
        row["all90"] = row["all60"] and outs["90d"]["pnl"] > 0
        # amplify screen: 60d at least +40 (base was ~52 at r=0.012) OR beat base 60 pnl
        if row["all60"]:
            hits60.append(row)
        if row["all90"]:
            hits90.append(row)
        if outs["60d"]["pnl"] > 30 or row["all60"]:
            top.append(row)
        if i % 40 == 0:
            print(f"... {i}/{len(configs)} h90={len(hits90)} h60={len(hits60)}", flush=True)

    hits90.sort(key=lambda x: x["60d"]["pnl"] + x["30d"]["pnl"], reverse=True)
    hits60.sort(key=lambda x: x["60d"]["pnl"] + x["30d"]["pnl"], reverse=True)
    top.sort(key=lambda x: x["score"], reverse=True)

    def show(title, rows, n=15):
        print(f"\n=== {title} ({len(rows)}) ===", flush=True)
        for r in rows[:n]:
            print(
                f"14={r['14d']['pnl']:7.1f} 30={r['30d']['pnl']:7.1f} "
                f"60={r['60d']['pnl']:7.1f} 90={r['90d']['pnl']:7.1f} "
                f"dd60={r['60d']['dd']:5.1f} {r['name']}",
                flush=True,
            )

    show("ALL90 by amplify", hits90)
    show("ALL60", hits60)
    show("TOP score", top)

    best = hits90[0] if hits90 else (hits60[0] if hits60 else None)
    # prefer highest 60d among all90 with dd < 20
    robust_amp = None
    for r in hits90:
        if r["60d"]["dd"] <= 18 and r["60d"]["pnl"] >= 50:
            robust_amp = r
            break
    if robust_amp is None and hits90:
        robust_amp = hits90[0]

    report = {
        "equity0": EQ,
        "baseline_orb_r012_60d": 51.6,
        "n_green90": len(hits90),
        "n_green60": len(hits60),
        "top90": hits90[:25],
        "top60": hits60[:15],
        "best": best,
        "robust_amp": robust_amp,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if robust_amp:
        # update recommend amplify section
        rec = json.loads(REC.read_text(encoding="utf-8")) if REC.exists() else {}
        rec["amplify_scaled"] = {
            "name": robust_amp["name"],
            "sim_kw": robust_amp["sim_kw"],
            "backtest": {k: robust_amp[k] for k in ("14d", "30d", "60d", "90d")},
            "note": "Higher risk_frac / stack / multi to amplify vs base ORB r=0.012",
        }
        # if clearly better 60d than base, offer as primary amplify choice
        if robust_amp["60d"]["pnl"] > 70:
            rec["amplify_primary"] = rec["amplify_scaled"]
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("BEST AMP", robust_amp["name"], robust_amp["60d"]["pnl"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
