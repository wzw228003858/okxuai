#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compact deep dig: find >=20/day profitable configs."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
from search_eth_profit import run  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_profit_search.json"


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))[-(14 * 1440) :]
    print("bars", len(rows), flush=True)
    biases = {
        "both": cmp.bias_none(rows),
        "macd5": cmp.bias_macd(rows, 5),
        "price5": cmp.bias_price_ema(rows, 5, 20),
    }

    cfgs = []
    for bias in biases:
        for fee in (0.0002, 0.00025, 0.0003, 0.0004, 0.0005):
            for tp, sl in (
                (5, 8),
                (5, 10),
                (6, 8),
                (6, 10),
                (6, 12),
                (8, 10),
                (8, 12),
                (10, 12),
                (10, 15),
            ):
                for hold in (45, 60, 75):
                    for cool in (1, 2):
                        for m1 in ("ema", "either"):
                            for mode in ("noadd", "add1"):
                                if fee >= 0.0005 and tp <= 5:
                                    continue
                                cfgs.append((bias, fee, tp, sl, hold, cool, m1, mode))

    print("cfgs", len(cfgs), flush=True)
    hits, best20 = [], []
    for i, (bias, fee, tp, sl, hold, cool, m1, mode) in enumerate(cfgs, 1):
        no_add = mode == "noadd"
        max_adds = 0 if no_add else (1 if mode == "add1" else 2)
        add_pts = 8.0 if max_adds == 1 else 10.0
        w = run(
            rows,
            biases[bias],
            add_pts=add_pts,
            tp_pts=float(tp),
            sl_pts=float(sl),
            max_adds=max_adds,
            max_hold=hold,
            cool=cool,
            fee=fee,
            no_add=no_add,
            sl_always=no_add,
            m1_mode=m1,
        )
        row = {
            "bias": bias,
            "fee": fee,
            "tp": tp,
            "sl": sl,
            "hold": hold,
            "cool": cool,
            "m1": m1,
            "mode": mode,
            **w,
        }
        if w["per_day"] >= 20:
            best20.append(row)
            if w["pnl"] > 0:
                hits.append(row)
        if i % 200 == 0:
            print(f"... {i}/{len(cfgs)} hits={len(hits)} freq20={len(best20)}", flush=True)

    hits.sort(key=lambda x: (x["pnl"], -x["dd"]), reverse=True)
    best20.sort(key=lambda x: x["pnl"], reverse=True)
    print(f"\nHITS={len(hits)}  (>=20/d & profit)", flush=True)
    for r in hits[:25]:
        print(
            f"pnl={r['pnl']:7.2f} /d={r['per_day']:5.1f} win={r['win']:5.1f}% dd={r['dd']:4.1f}% "
            f"{r['bias']} fee={r['fee']} tp{r['tp']}/sl{r['sl']} h{r['hold']} c{r['cool']} "
            f"{r['m1']} {r['mode']}",
            flush=True,
        )
    if not hits:
        print("No hits. Top >=20/d by pnl:", flush=True)
        for r in best20[:20]:
            print(
                f"pnl={r['pnl']:7.2f} /d={r['per_day']:5.1f} win={r['win']:5.1f}% "
                f"{r['bias']} fee={r['fee']} tp{r['tp']}/sl{r['sl']} {r['mode']}",
                flush=True,
            )

    # fee sensitivity on best hit template
    sens = []
    if hits:
        t = hits[0]
        for fee in (0.0002, 0.00025, 0.0003, 0.00035, 0.0004, 0.00045, 0.0005):
            w = run(
                rows,
                biases[t["bias"]],
                add_pts=8.0 if t["mode"] == "add1" else 10.0,
                tp_pts=float(t["tp"]),
                sl_pts=float(t["sl"]),
                max_adds=0 if t["mode"] == "noadd" else (1 if t["mode"] == "add1" else 2),
                max_hold=t["hold"],
                cool=t["cool"],
                fee=fee,
                no_add=t["mode"] == "noadd",
                sl_always=t["mode"] == "noadd",
                m1_mode=t["m1"],
            )
            sens.append({"fee": fee, "pnl": w["pnl"], "per_day": w["per_day"], "win": w["win"]})
        print("\nFee sensitivity on #1 hit:", sens, flush=True)

    OUT.write_text(
        json.dumps({"hits": hits[:40], "best20": best20[:40], "fee_sens": sens}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
