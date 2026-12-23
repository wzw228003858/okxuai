#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU-tuned search: 500U, aim profit on 30d (freq secondary)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_profit_500.json"

eng.CT = 0.001
EQUITY0 = 500.0


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    rows30 = all_rows[-(30 * 1440) :]
    rows14 = all_rows[-(14 * 1440) :]
    both30 = cmp.bias_none(rows30)
    both14 = cmp.bias_none(rows14)
    print(f"30d bars={len(rows30)} px={rows30[-1][4]} equity={EQUITY0}", flush=True)

    hits = []
    tested = 0
    soft_tps = [(4, 6), (6, 8), (8, 12), (10, 15), (12, 18), (None, 10), (None, 15)]
    for soft, tp in soft_tps:
        for add in (12, 15, 20, 25):
            for sl in (25, 30, 40, 50):
                if sl < tp * 1.5:
                    continue
                for hold in (150, 180):
                    for cool in (1, 2):
                        for fee in (0.0002,):
                            for m1 in ("either", "ema"):
                                tested += 1
                                w = eng.run_v2(
                                    rows30,
                                    both30,
                                    equity0=EQUITY0,
                                    add_pts=float(add),
                                    tp_pts=float(tp),
                                    sl_pts=float(sl),
                                    max_adds=3,
                                    max_hold=hold,
                                    cool=cool,
                                    fee=fee,
                                    m1=m1,
                                    soft_tp=None if soft is None else float(soft),
                                )
                                if w["pnl"] > 0:
                                    hits.append(
                                        {
                                            "soft": soft,
                                            "tp": tp,
                                            "add": add,
                                            "sl": sl,
                                            "hold": hold,
                                            "cool": cool,
                                            "fee": fee,
                                            "m1": m1,
                                            **w,
                                            "ret_pct": round(w["pnl"] / EQUITY0 * 100, 2),
                                        }
                                    )
                                if tested % 100 == 0:
                                    print(f"... {tested} pos={len(hits)}", flush=True)

    hits.sort(key=lambda x: (x["pnl"], x["per_day"]), reverse=True)
    print(f"\ntested={tested} hits(pnl>0 & /d>=15)={len(hits)}", flush=True)
    for h in hits[:20]:
        print(
            f"pnl={h['pnl']:7.2f} ({h['ret_pct']:+5.1f}%) /d={h['per_day']:5.1f} "
            f"win={h['win']:5.1f}% dd={h['dd']:5.1f} soft={h['soft']} tp={h['tp']} "
            f"add={h['add']} sl={h['sl']} h={h['hold']} c={h['cool']} fee={h['fee']} {h['m1']}",
            flush=True,
        )

    # if no freq hits, show best pnl regardless of freq
    best_any = []
    for soft, tp, add, sl, hold, cool, fee, m1 in [
        (8, 12, 20, 40, 150, 1, 0.0002, "either"),
        (10, 15, 25, 50, 180, 2, 0.0002, "ema"),
        (6, 10, 15, 30, 150, 1, 0.0002, "either"),
        (12, 18, 25, 50, 180, 1, 0.0002, "either"),
        (5, 8, 12, 25, 180, 1, 0.0002, "either"),
    ]:
        pass

    # broader best-pnl scan (smaller)
    any_pos = []
    for soft, tp in ((None, 10), (8, 12), (10, 15), (12, 18), (15, 20)):
        for add, sl in ((15, 30), (20, 40), (25, 50)):
            for hold, cool in ((150, 1), (180, 1), (180, 2)):
                w = eng.run_v2(
                    rows30,
                    both30,
                    equity0=EQUITY0,
                    add_pts=float(add),
                    tp_pts=float(tp),
                    sl_pts=float(sl),
                    max_adds=3,
                    max_hold=hold,
                    cool=cool,
                    fee=0.0002,
                    m1="either",
                    soft_tp=None if soft is None else float(soft),
                )
                any_pos.append({"soft": soft, "tp": tp, "add": add, "sl": sl, "hold": hold, "cool": cool, **w, "ret_pct": round(w["pnl"] / EQUITY0 * 100, 2)})
    any_pos.sort(key=lambda x: x["pnl"], reverse=True)
    print("\nBest pnl (no freq filter) top10:", flush=True)
    for h in any_pos[:10]:
        print(
            f"pnl={h['pnl']:7.2f} /d={h['per_day']:5.1f} soft={h['soft']} tp={h['tp']} add={h['add']} sl={h['sl']} h={h['hold']}",
            flush=True,
        )

    # retest top hits on 14d if any
    verified = []
    for h in hits[:5]:
        w = eng.run_v2(
            rows14,
            both14,
            equity0=EQUITY0,
            add_pts=float(h["add"]),
            tp_pts=float(h["tp"]),
            sl_pts=float(h["sl"]),
            max_adds=3,
            max_hold=h["hold"],
            cool=h["cool"],
            fee=h["fee"],
            m1=h["m1"],
            soft_tp=None if h["soft"] is None else float(h["soft"]),
        )
        verified.append({**h, "pnl_14d": w["pnl"], "per_day_14d": w["per_day"], "win_14d": w["win"]})

    # merge into existing report structure
    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    prev.update(
        {
            "inst": "XAU-USDT-SWAP",
            "equity0": EQUITY0,
            "ctVal": eng.CT,
            "eth_params_note": "ETH赚钱参数直接搬XAU：14/30/60天全亏，见 windows",
            "xau_search_30d": {
                "hits_ge15d": hits[:30],
                "best_pnl_no_freq": any_pos[:15],
                "verified_14d": verified,
            },
        }
    )
    OUT.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
