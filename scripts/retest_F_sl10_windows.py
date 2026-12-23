#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F dual-hour + 10% SL on live OKX candles: 30d / 90d / 180d. Backtest only."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "retest_F_sl10_live_windows.json"
SL = 0.10
LEVER = 2.0
GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [0, 1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}


def refresh_panel() -> dict:
    panel = d.load_panel()
    print(f"refresh tip 1H for {len(panel)} insts (OKX live market)...", flush=True)
    out = {}
    for i, (inst, rows) in enumerate(panel.items()):
        try:
            fresh = ensure_candles(inst, "1H", limit=max(len(rows), 9000), refresh_tip=True)
            out[inst] = fresh if len(fresh) >= 3000 else rows
            if (i + 1) % 5 == 0:
                print(f"  {i+1}/{len(panel)}", flush=True)
            time.sleep(0.05)
        except Exception as e:
            print(f"  tip fail {inst}: {e}", flush=True)
            out[inst] = rows
    return out


def main() -> int:
    panel = refresh_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=3))
    days = d.day_pnls(legs, GATES, 3, LEVER, sl=SL, mode="calendar")
    print(f"calendar days={len(days)} {days[0]['day']} -> {days[-1]['day']}", flush=True)
    print(f"F both-hours SL=10% lever={LEVER}x equity0=500  (OKX live candles)", flush=True)
    print(f"{'window':>8} {'pnl':>8} {'dd':>6} {'win':>6} {'n':>4} {'min_eq':>7} blew  range", flush=True)

    # 1m / 3m / 6m ≈ 30 / 90 / 180 calendar trade-days
    windows = {}
    labels = [(30, "1m"), (90, "3m"), (180, "6m")]
    for n, lab in labels:
        w = days[-n:] if len(days) > n else days
        r = d.run_path(w)
        rng = f"{w[0]['day']}->{w[-1]['day']}" if w else "-"
        windows[lab] = {**r, "calendar_days": n, "range": rng, "n_sl": sum(x.get("n_sl", 0) for x in w)}
        print(
            f"{lab:>8} {r['pnl']:8.1f} {r['dd']:6.2f} {r['win']:6.1f} {r['n']:4d} "
            f"{r['min_eq']:7.1f} {str(r['blew']):5s} {rng}",
            flush=True,
        )

    # 30d segments inside 6m
    print("\n6m / 30d segments (recent -> older):", flush=True)
    w180 = days[-180:] if len(days) > 180 else days
    segs = []
    for s in range(6):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(w180):
            break
        chunk = w180[-hi:] if lo == 0 else w180[-hi:-lo]
        rr = d.run_path(chunk)
        print(
            f"  seg{s+1} {chunk[0]['day']}->{chunk[-1]['day']} "
            f"pnl={rr['pnl']:.1f} dd={rr['dd']:.1f} win={rr['win']:.1f} blew={rr['blew']}",
            flush=True,
        )
        segs.append({"seg": s + 1, "range": f"{chunk[0]['day']}->{chunk[-1]['day']}", **rr})

    report = {
        "live_candles": True,
        "live_trading": False,
        "name": "F_both_hours_sl10",
        "sl": SL,
        "lever": LEVER,
        "equity0": 500.0,
        "gates": GATES,
        "data_range": {"first": days[0]["day"], "last": days[-1]["day"], "n": len(days)},
        "windows": windows,
        "segments_30d_in_6m": segs,
        "note": "Backtest on OKX live market 1H store (tip-refreshed); not placing live orders.",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
