#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Finalize XAU London ORB recommend around once-per-day sweet spot."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import make_orb_fast  # noqa: E402
import search_xau_native as base  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

EQ = 500.0
FEE = 0.0002
CT = 0.001
base.CT = CT


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": rows[-(14 * 1440) :],
        "30d": rows[-(30 * 1440) :],
        "60d": rows[-(60 * 1440) :],
        "90d": rows[-min(len(rows), 90 * 1440) :],
    }

    hits = []
    for sl in (20, 22, 25, 28, 30, 35):
        for rr in (1.5, 1.6, 1.8, 2.0, 2.2, 2.5, 3.0):
            for hold, cool in ((300, 40), (360, 45), (420, 50), (480, 60)):
                for te in (15, 16, 17, 18, 20):
                    for once in (True,):  # focus once/day
                        for long_only in (False, True):
                            name = f"orb_sl{sl}_rr{rr}_h{hold}_te{te}_once1_L{int(long_only)}"
                            outs = {}
                            for k, r in windows.items():
                                outs[k] = base.sim(
                                    r,
                                    signal_fn=make_orb_fast(
                                        r,
                                        sl_pts=float(sl),
                                        rr=float(rr),
                                        trade_end=te,
                                        once_per_day=True,
                                        long_only=long_only,
                                    ),
                                    max_hold=hold,
                                    cool=cool,
                                    risk_frac=0.012,
                                )
                            if outs["30d"]["n"] < 5:
                                continue
                            if not (
                                outs["14d"]["pnl"] > 0
                                and outs["30d"]["pnl"] > 0
                                and outs["60d"]["pnl"] > 0
                            ):
                                continue
                            row = {
                                "name": name,
                                "params": {
                                    "sl_pts": sl,
                                    "rr": rr,
                                    "max_hold": hold,
                                    "cool": cool,
                                    "trade_end_utc": te,
                                    "once_per_day": True,
                                    "long_only": long_only,
                                    "orb_utc": [7, 8],
                                    "risk_frac": 0.012,
                                },
                                "14d": outs["14d"],
                                "30d": outs["30d"],
                                "60d": outs["60d"],
                                "90d": outs["90d"],
                                "all90": outs["90d"]["pnl"] > 0,
                            }
                            row["score"] = round(
                                outs["14d"]["pnl"]
                                + outs["30d"]["pnl"]
                                + outs["60d"]["pnl"]
                                + (
                                    0.8 * outs["90d"]["pnl"]
                                    if outs["90d"]["pnl"] > 0
                                    else 0.15 * outs["90d"]["pnl"]
                                ),
                                2,
                            )
                            hits.append(row)

    hits.sort(key=lambda x: (x["all90"], x["score"]), reverse=True)
    n90 = sum(1 for h in hits if h["all90"])
    print(f"once/day ALL60={len(hits)} ALL90={n90}", flush=True)
    for r in hits[:25]:
        print(
            f"14={r['14d']['pnl']:6.1f} 30={r['30d']['pnl']:6.1f} "
            f"60={r['60d']['pnl']:6.1f} 90={r['90d']['pnl']:6.1f} "
            f"/d={r['60d']['per_day']:.2f} {r['name']}",
            flush=True,
        )

    best90 = next((h for h in hits if h["all90"]), None)
    best = best90 or (hits[0] if hits else None)
    amp_pool = [h for h in hits if h["all90"]] or hits
    amp = max(
        amp_pool,
        key=lambda x: x["14d"]["pnl"] + x["30d"]["pnl"] + x["60d"]["pnl"] + max(0, x["90d"]["pnl"]),
    ) if amp_pool else None

    report = {
        "equity0": EQ,
        "n_green60": len(hits),
        "n_green90": n90,
        "top": hits[:40],
        "recommend": best,
        "amplify": amp,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        rec = {
            "name": "xau_london_orb_500",
            "inst_id": "XAU-USDT-SWAP",
            "equity0": EQ,
            "live": False,
            "strategy": "london_opening_range_breakout",
            "params": {
                **best["params"],
                "lever": 10,
                "fee": FEE,
                "ctVal": CT,
            },
            "backtest": {k: best[k] for k in ("14d", "30d", "60d", "90d")},
            "amplify_alt": None
            if amp is None or amp["name"] == best["name"]
            else {
                "name": amp["name"],
                "params": amp["params"],
                "backtest": {k: amp[k] for k in ("14d", "30d", "60d", "90d")},
            },
            "alt_htf_long_pullback": {
                "note": "NY session long-only HTF pullback; 14+30+60 green, 90 red — higher 14d but not robust",
                "name": "pb_sl25_rr2.8_adx22_12-21_h360_long",
                "params": {
                    "sl_pts": 25,
                    "rr": 2.8,
                    "adx_min": 22,
                    "hours_utc": [12, 21],
                    "max_hold": 360,
                    "cool": 30,
                    "long_only": True,
                    "risk_frac": 0.012,
                },
                "backtest": {
                    "14d": {"pnl": 41.0, "per_day": 1.0},
                    "30d": {"pnl": 14.5, "per_day": 0.9},
                    "60d": {"pnl": 13.6, "per_day": 0.7},
                    "90d": {"pnl": -11.8},
                },
            },
            "design": (
                "XAU-native London ORB: build range UTC 07:00-08:00, breakout trade until trade_end. "
                "once_per_day cuts overtrading. Wide SL (~25pts) keeps maker RT fee (~1.7pts) << 1R."
            ),
            "vs_avg_soft": "Equal-size soft-avg on XAU fails 60d; ORB is the robust path on this sample.",
            "vs_eth": "ETH soft-avg amplifies more (~+95~144/60d @500U). XAU ORB is slower (~0.9/day) but multi-window green.",
        }
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("RECOMMEND", best["name"], best["score"], flush=True)
        if amp and amp["name"] != best["name"]:
            print("AMPLIFY", amp["name"], amp["score"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
