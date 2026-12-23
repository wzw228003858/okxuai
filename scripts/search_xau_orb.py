#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU London Opening-Range Breakout — fee-aware wide stops."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import search_xau_native as base  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

EQ = 500.0
FEE = 0.0002
CT = 0.001
base.CT = CT


def utc_hour(ts_ms: int) -> int:
    return (ts_ms // 1000) % 86400 // 3600


def make_orb_fast(
    candles,
    *,
    sl_pts: float,
    rr: float,
    orb_start: int = 7,
    orb_end: int = 8,
    trade_end: int = 16,
    once_per_day: bool = False,
    long_only: bool = False,
):
    _o, _h, _l, c = base.prep(candles)
    day_orb: dict[int, list[float]] = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if orb_start <= hr < orb_end:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))
    traded: set[int] = set()

    def signal_fn(i, rows):
        if i < 120:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < orb_end or hr >= trade_end:
            return None
        day = ts // 86400000
        if day not in day_orb:
            return None
        orb_h, orb_l = day_orb[day]
        if orb_h - orb_l < 2:
            return None
        if once_per_day and day in traded:
            return None
        entry = float(rows[i + 1][1])
        if c[i] > orb_h and c[i - 1] <= orb_h:
            if once_per_day:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if (not long_only) and c[i] < orb_l and c[i - 1] >= orb_l:
            if once_per_day:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": all_rows[-(14 * 1440) :],
        "30d": all_rows[-(30 * 1440) :],
        "60d": all_rows[-(60 * 1440) :],
        "90d": all_rows[-min(len(all_rows), 90 * 1440) :],
    }
    print("ORB refine eq=500", flush=True)

    hits60 = []
    configs = []
    # focused around validated sweet spot (sl~20-30, hold~360)
    for sl in (20, 22, 25, 28, 30):
        for rr in (1.6, 1.8, 2.0, 2.2, 2.5, 3.0, 3.5):
            for hold, cool in ((300, 40), (360, 45), (420, 50)):
                for te in (16, 18):
                    for once in (False, True):
                        for long_only in (False, True):
                            configs.append((sl, rr, hold, cool, te, once, long_only))
    print("configs", len(configs), flush=True)
    for i, (sl, rr, hold, cool, te, once, long_only) in enumerate(configs, 1):
        name = f"orb_sl{sl}_rr{rr}_h{hold}_te{te}_once{int(once)}_L{int(long_only)}"
        outs = {}
        for k, rows in windows.items():
            outs[k] = base.sim(
                rows,
                signal_fn=make_orb_fast(
                    rows,
                    sl_pts=float(sl),
                    rr=float(rr),
                    trade_end=te,
                    once_per_day=once,
                    long_only=long_only,
                ),
                max_hold=hold,
                cool=cool,
                risk_frac=0.012,
            )
        if i % 50 == 0:
            print(f"... {i}/{len(configs)} hits={len(hits60)}", flush=True)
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
                "once_per_day": once,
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
            + (0.8 * outs["90d"]["pnl"] if outs["90d"]["pnl"] > 0 else 0.2 * outs["90d"]["pnl"]),
            2,
        )
        hits60.append(row)

    hits60.sort(key=lambda x: (x["all90"], x["score"]), reverse=True)
    n90 = sum(1 for h in hits60 if h["all90"])
    print(f"ALL60={len(hits60)} ALL90={n90}", flush=True)
    for r in hits60[:30]:
        print(
            f"14={r['14d']['pnl']:6.1f} 30={r['30d']['pnl']:6.1f} "
            f"60={r['60d']['pnl']:6.1f} 90={r['90d']['pnl']:6.1f} "
            f"/d={r['60d']['per_day']:.2f} {r['name']}",
            flush=True,
        )

    # prefer all90, else best all60 by score
    best90 = next((h for h in hits60 if h["all90"]), None)
    best = best90 or (hits60[0] if hits60 else None)

    # also pick max amplify among all90
    amp = None
    pool = [h for h in hits60 if h["all90"]] or hits60
    if pool:
        amp = max(pool, key=lambda x: x["60d"]["pnl"] + x["30d"]["pnl"] + x["14d"]["pnl"])

    report = {
        "equity0": EQ,
        "n_green60": len(hits60),
        "n_green90": n90,
        "top": hits60[:40],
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
                "params": amp["params"],
                "backtest": {k: amp[k] for k in ("14d", "30d", "60d", "90d")},
            },
            "alt_htf_long_pullback": {
                "note": "NY session long-only HTF pullback; 14+30+60 green, 90 red",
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
                "XAU-native: London ORB (UTC 7-8 range break during London). "
                "Wide SL (>=18pts) so maker RT fee (~1.7pts) << 1R. Maker fee 2bps."
            ),
            "vs_eth": (
                "Amplify ceiling lower than ETH soft-avg (~+95~144/60d). "
                "XAU ORB is the robust no-loss style on this sample; ~1 trade/day."
            ),
        }
        REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        print("RECOMMEND", best["name"], "score", best["score"], flush=True)
        if amp and amp["name"] != best["name"]:
            print("AMPLIFY", amp["name"], amp["score"], flush=True)
    else:
        print("NO all60 ORB", flush=True)
    print("wrote", OUT, REC if best else OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
