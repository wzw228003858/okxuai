#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare live ESP SL vs backtest SL short legs for common traits."""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

SL = 0.10
OUT = ROOT / "runs" / "bt_flows" / "sl_commons_esp.json"


def analyze(legs: list[dict]) -> dict:
    rows = []
    for x in legs:
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        m = d.leg_metrics(x["o"], x["h"], x["l"], x["c"], "sell")
        bounce = (float(x["h"]) / float(x["o"]) - 1.0) if x["o"] else 0
        rows.append(
            {
                **{k: x[k] for k in ("day", "bj_hour", "inst", "rank_ret", "vol", "dispersion")},
                "o": x["o"],
                "h": x["h"],
                "l": x["l"],
                "c": x["c"],
                "exit": reason,
                "mae": m["mae"],
                "eod": m["eod"],
                "bounce_hi": bounce,
                "abs_rank": abs(float(x["rank_ret"])),
            }
        )

    sl = [r for r in rows if r["exit"] == "sl"]
    eod = [r for r in rows if r["exit"] != "sl"]
    esp_sl = [r for r in sl if r["inst"] == "ESP-USDT-SWAP"]
    esp_all = [r for r in rows if r["inst"] == "ESP-USDT-SWAP"]

    def avg(xs, key):
        return round(sum(x[key] for x in xs) / len(xs), 4) if xs else None

    def pct(xs, pred):
        return round(100 * sum(1 for x in xs if pred(x)) / len(xs), 1) if xs else None

    by_inst = Counter(r["inst"] for r in sl)
    # buckets
    def bucket_abs_ret(a):
        if a < 0.05:
            return "3-5%"
        if a < 0.08:
            return "5-8%"
        if a < 0.12:
            return "8-12%"
        if a < 0.20:
            return "12-20%"
        return "20-30%"

    sl_abs = Counter(bucket_abs_ret(r["abs_rank"]) for r in sl)
    eod_abs = Counter(bucket_abs_ret(r["abs_rank"]) for r in eod)
    sl_hour = Counter(r["bj_hour"] for r in sl)
    # bounce among SL: high touched >=10% by definition
    # how often SL then close still elevated vs recovered
    sl_close_still_up = pct(sl, lambda r: r["c"] > r["o"] * 1.05)

    # ESP specific history
    esp_hist = []
    for r in esp_all:
        esp_hist.append(
            {
                "day": r["day"],
                "hour": r["bj_hour"],
                "rank_ret": round(r["rank_ret"], 4),
                "vol": round(r["vol"], 0),
                "disp": round(r["dispersion"], 4),
                "exit": r["exit"],
                "bounce_hi": round(r["bounce_hi"] * 100, 2),
                "eod_ret": round(r["eod"] * 100, 2),
                "o": r["o"],
                "h": r["h"],
                "c": r["c"],
            }
        )

    return {
        "n_legs": len(rows),
        "n_sl": len(sl),
        "sl_rate_pct": round(100 * len(sl) / len(rows), 1) if rows else 0,
        "esp": {
            "n": len(esp_all),
            "n_sl": len(esp_sl),
            "sl_rate_pct": round(100 * len(esp_sl) / len(esp_all), 1) if esp_all else 0,
            "history": esp_hist,
        },
        "sl_vs_eod": {
            "sl_avg_abs_rank_ret": avg(sl, "abs_rank"),
            "eod_avg_abs_rank_ret": avg(eod, "abs_rank"),
            "sl_avg_vol": avg(sl, "vol"),
            "eod_avg_vol": avg(eod, "vol"),
            "sl_avg_disp": avg(sl, "dispersion"),
            "eod_avg_disp": avg(eod, "dispersion"),
            "sl_avg_bounce_hi_pct": round((avg(sl, "bounce_hi") or 0) * 100, 2),
            "eod_avg_bounce_hi_pct": round((avg(eod, "bounce_hi") or 0) * 100, 2),
            "sl_close_still_up_5pct_pct": sl_close_still_up,
            "sl_abs_rank_buckets": dict(sl_abs),
            "eod_abs_rank_buckets": dict(eod_abs),
            "sl_by_hour": dict(sl_hour),
        },
        "top_sl_inst": by_inst.most_common(15),
        # live ESP-like: moderate prior dump 3-12%, then intraday +10% bounce
        "live_like_filter": {
            "desc": "short SL & prior |ret| 3-12% & bounce_hi>=10%",
            "n_sl_live_like": sum(
                1 for r in sl if 0.03 <= r["abs_rank"] < 0.12 and r["bounce_hi"] >= 0.10
            ),
            "pct_of_all_sl": pct(
                sl, lambda r: 0.03 <= r["abs_rank"] < 0.12 and r["bounce_hi"] >= 0.10
            ),
            "pct_of_all_legs": pct(
                rows, lambda r: 0.03 <= r["abs_rank"] < 0.12 and r["bounce_hi"] >= 0.10 and r["exit"] == "sl"
            ),
        },
    }


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    # focus last 365 trading days window set
    days = sorted({x["day"] for x in legs})
    keep = set(days[-365:] if len(days) > 365 else days)
    wlegs = [x for x in legs if x["day"] in keep]
    full = analyze(legs)
    y1 = analyze(wlegs)
    # also recent 90d
    keep90 = set(days[-90:] if len(days) > 90 else days)
    m90 = analyze([x for x in legs if x["day"] in keep90])

    live = {
        "inst": "ESP-USDT-SWAP",
        "side": "short",
        "opened": [
            {"session": "h00", "avg": 0.065273, "sl": 0.07181, "sz": 24},
            {"session": "h00_add", "avg": 0.064783, "sl": 0.07148, "sz": 40},
            {"session": "h01", "avg": 0.064801, "sl": 0.07129, "sz": 64},
        ],
        "pos_avg": 0.0648836,
        "sl_triggers": [0.07129, 0.07148, 0.07181],
        "close_time_bj": "2026-08-09 17:25~17:26",
        "close_avg": 0.071474,
        "realized_pnl": -86.55,
        "pnl_ratio_on_margin": -0.521,
        "adverse_move_pct": round((0.071474 / 0.0648836 - 1) * 100, 2),
        "hold_hours_approx": 17.1,
        "note": "three attach-SL ladders fired as last climbed through each trigger; H/ALLO still open",
    }

    report = {"live_esp_sl": live, "full_sample": full, "last_365d_days": y1, "last_90d": m90}
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== LIVE ESP ===", flush=True)
    print(json.dumps(live, ensure_ascii=False, indent=2), flush=True)
    for name, block in (("90d", m90), ("365d", y1), ("full", full)):
        print(f"\n=== BT {name} ===", flush=True)
        print(
            f"legs={block['n_legs']} sl={block['n_sl']} ({block['sl_rate_pct']}%)  "
            f"ESP {block['esp']['n']} sl={block['esp']['n_sl']} ({block['esp']['sl_rate_pct']}%)",
            flush=True,
        )
        print("SL vs EOD:", block["sl_vs_eod"], flush=True)
        print("top SL inst:", block["top_sl_inst"][:8], flush=True)
        print("live-like:", block["live_like_filter"], flush=True)
        if block["esp"]["history"]:
            print("ESP history:", flush=True)
            for h in block["esp"]["history"]:
                print(" ", h, flush=True)
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
