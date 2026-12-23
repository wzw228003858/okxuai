#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mid/high freq XAU: ORB multi + session pullback (fee-aware)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import make_orb_v3  # noqa: E402
from search_xau_wide import make_htf_pullback  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
import search_xau_native as base  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_midfreq.json"
base.CT = 0.001


def summarize(trades, days):
    n = len(trades)
    pnl = sum(t["pnl"] for t in trades)
    eq = 500.0
    peak = 500.0
    dd = 0.0
    for t in trades:
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    return {
        "n": n,
        "per_day": round(n / max(days, 1e-9), 2),
        "pnl": round(pnl, 2),
        "win": round(wins / n * 100, 2) if n else 0,
        "dd": round(dd, 2),
        "ret_pct": round((eq - 500) / 500 * 100, 2),
    }


def eval_maker(rows_map, maker, **sk):
    out = {}
    for k, rows in rows_map.items():
        days = len(rows) / 1440.0
        trades = sim_trades(rows, maker(rows), **sk)
        out[k] = summarize(trades, days)
    return out


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    rows_map = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 365)}
    print(f"midfreq days≈{len(rows)/1440:.1f}", flush=True)

    cfgs = []
    # ORB multi (no once) with 1H filter
    for once in (False, True):
        for rr in (1.2, 1.5, 1.8, 2.2):
            for sl in (18, 22, 28):
                for te in (16, 18, 21):
                    for risk in (0.015, 0.03):
                        cfgs.append(
                            (
                                f"orb1h_once{int(once)}_rr{rr}_sl{sl}_te{te}_r{risk}",
                                lambda r, rr=rr, sl=sl, te=te, once=once: make_orb_v3(
                                    r,
                                    sl_pts=sl,
                                    rr=rr,
                                    trade_end=te,
                                    once_per_day=once,
                                    side_tf=60,
                                    require_tf=True,
                                ),
                                dict(max_hold=360, cool=15 if not once else 45, risk_frac=risk, margin_cap=0.5),
                            )
                        )

    # HTF pullback both sides — more signals
    for sl in (18, 22, 28):
        for rr in (1.2, 1.5, 1.8):
            for hours in ((7, 21), (0, 24), (12, 21)):
                for risk in (0.015, 0.03):
                    cfgs.append(
                        (
                            f"pb_sl{sl}_rr{rr}_{hours[0]}-{hours[1]}_r{risk}",
                            lambda r, sl=sl, rr=rr, hours=hours: make_htf_pullback(
                                r, sl_pts=sl, rr=rr, adx_min=18, hours=hours, long_only=False
                            ),
                            dict(max_hold=240, cool=10, risk_frac=risk, margin_cap=0.5),
                        )
                    )

    print("configs", len(cfgs), flush=True)
    hits = []
    for i, (name, maker, sk) in enumerate(cfgs, 1):
        try:
            w30 = eval_maker({"30d": rows_map["30d"]}, maker, **sk)["30d"]
        except Exception:
            continue
        if w30["pnl"] <= 0 or w30["per_day"] < 2.0:
            if i % 40 == 0:
                print(f"... {i}/{len(cfgs)} hits={len(hits)}", flush=True)
            continue
        try:
            outs = eval_maker(rows_map, maker, **sk)
        except Exception:
            continue
        row = {"name": name, "sim_kw": sk, "windows": outs}
        row["all60"] = outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0 and outs["60d"]["pnl"] > 0
        row["all180"] = row["all60"] and outs["180d"]["pnl"] > 0
        row["all365"] = row["all180"] and outs["365d"]["pnl"] > 0
        row["pd"] = outs["30d"]["per_day"]
        row["score"] = outs["30d"]["pnl"] + (50 if row["all365"] else 0) + (20 if row["all180"] else 0) + outs["30d"]["per_day"] * 3
        if row["all60"] or (outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0 and outs["365d"]["pnl"] > 0):
            hits.append(row)
        if i % 40 == 0:
            print(f"... {i}/{len(cfgs)} hits={len(hits)}", flush=True)

    hits.sort(key=lambda x: (x["all365"], x["all180"], x["pd"], x["score"]), reverse=True)
    print(f"\nhits={len(hits)} year={[h for h in hits if h['all365']]}", flush=True)
    for r in hits[:20]:
        w = r["windows"]
        print(
            f"pd={r['pd']:4.1f} 14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} "
            f"60={w['60d']['pnl']:7.1f} 180={w['180d']['pnl']:7.1f} 365={w['365d']['pnl']:7.1f} "
            f"y={r['all365']} {r['name']}",
            flush=True,
        )
    OUT.write_text(
        json.dumps({"hits": hits[:40], "n": len(hits)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
