#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deeper XAU dig: multi-window non-loss + maximize pnl (500U)."""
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
OUT = ROOT / "runs" / "backtest_xau_amplify.json"
REC = ROOT / "runs" / "recommend_xau_avg.json"

eng.CT = 0.001
EQ = 500.0


def run_win(rows, bias, **kw):
    w = eng.run_v2(rows, bias, equity0=EQ, **kw)
    w["ret_pct"] = round(w["pnl"] / EQ * 100, 2)
    return w


def slim(c):
    if not c:
        return None
    return {
        "bias": c["bias"],
        "soft_tp": c["soft_tp"],
        "tp_pts": c["tp_pts"],
        "add_pts": c["add_pts"],
        "sl_pts": c["sl_pts"],
        "max_adds": c["max_adds"],
        "max_hold": c["max_hold"],
        "cool": c["cool"],
        "fee": c["fee"],
        "m1": c["m1"],
        "score": c["score"],
        "14d": c["14d"],
        "30d": c["30d"],
        "60d": c["60d"],
        "90d": c["90d"],
    }


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    wins = {
        "14d": all_rows[-(14 * 1440) :],
        "30d": all_rows[-(30 * 1440) :],
        "60d": all_rows[-(60 * 1440) :],
        "90d": all_rows[-(90 * 1440) :] if len(all_rows) >= 90 * 1440 else all_rows,
    }
    print(f"bars total={len(all_rows)} px={all_rows[-1][4]} equity={EQ}", flush=True)

    bias_builders = {
        "both": lambda r: cmp.bias_none(r),
        "macd5": lambda r: cmp.bias_macd(r, 5),
        "chop15": lambda r: cmp.bias_ema_regime_skip_chop(r, 15, adx_min=22, mode="flat"),
        "price5": lambda r: cmp.bias_price_ema(r, 5, 20),
    }
    biases = {name: {k: fn(v) for k, v in wins.items()} for name, fn in bias_builders.items()}

    soft_tps = [(12, 15), (12, 18), (14, 18), (15, 20), (18, 25), (None, 18), (None, 25)]
    add_sl = [(10, 40), (12, 50), (15, 50), (15, 60), (20, 60), (20, 80)]
    holds = [150, 180, 240]
    cools = [1, 2]
    add_modes = [3, 2, 1, 0]

    candidates = []
    tested = 0
    for bias_name in biases:
        for soft, tp in soft_tps:
            for add, sl in add_sl:
                if sl < tp:
                    continue
                for hold in holds:
                    for cool in cools:
                        for max_adds in add_modes:
                            if max_adds == 0 and hold > 180:
                                continue
                            tested += 1
                            kw = dict(
                                add_pts=float(add),
                                tp_pts=float(tp),
                                sl_pts=float(sl),
                                max_adds=int(max_adds),
                                max_hold=hold,
                                cool=cool,
                                fee=0.0002,
                                m1="either",
                                soft_tp=None if soft is None else float(soft),
                            )
                            w30 = run_win(wins["30d"], biases[bias_name]["30d"], **kw)
                            if w30["pnl"] < 8 or w30["per_day"] < 5:
                                if tested % 200 == 0:
                                    print(f"... {tested} cand={len(candidates)}", flush=True)
                                continue
                            w14 = run_win(wins["14d"], biases[bias_name]["14d"], **kw)
                            if w14["pnl"] <= 0:
                                continue
                            w60 = run_win(wins["60d"], biases[bias_name]["60d"], **kw)
                            w90 = run_win(wins["90d"], biases[bias_name]["90d"], **kw)
                            score = w30["pnl"] * 1.2 + w14["pnl"]
                            score += w60["pnl"] * (0.8 if w60["pnl"] > 0 else 0.35)
                            score += w90["pnl"] * (0.4 if w90["pnl"] > 0 else 0.15)
                            candidates.append(
                                {
                                    "bias": bias_name,
                                    **kw,
                                    "14d": w14,
                                    "30d": w30,
                                    "60d": w60,
                                    "90d": w90,
                                    "all60_green": w14["pnl"] > 0 and w30["pnl"] > 0 and w60["pnl"] > 0,
                                    "all90_green": w14["pnl"] > 0
                                    and w30["pnl"] > 0
                                    and w60["pnl"] > 0
                                    and w90["pnl"] > 0,
                                    "score": round(score, 2),
                                }
                            )
                            if tested % 200 == 0:
                                print(f"... {tested} cand={len(candidates)}", flush=True)

    candidates.sort(key=lambda x: x["score"], reverse=True)
    green60 = [c for c in candidates if c["all60_green"]]
    green90 = [c for c in candidates if c["all90_green"]]
    dual = [c for c in candidates if c["14d"]["pnl"] > 0 and c["30d"]["pnl"] > 0]
    dual.sort(key=lambda x: (x["60d"]["pnl"], x["30d"]["pnl"]), reverse=True)

    print(
        f"\ntested={tested} cand={len(candidates)} green60={len(green60)} green90={len(green90)}",
        flush=True,
    )

    def show(title, rows, n=12):
        print(f"\n=== {title} ===", flush=True)
        for c in rows[:n]:
            print(
                f"sc={c['score']:7.1f} 14={c['14d']['pnl']:6.1f}(/d{c['14d']['per_day']:.1f}) "
                f"30={c['30d']['pnl']:6.1f}(/d{c['30d']['per_day']:.1f}) "
                f"60={c['60d']['pnl']:6.1f}(/d{c['60d']['per_day']:.1f}) "
                f"90={c['90d']['pnl']:6.1f} | "
                f"{c['bias']} soft={c['soft_tp']} tp={c['tp_pts']} add={c['add_pts']} "
                f"sl={c['sl_pts']} adds={c['max_adds']} h={c['max_hold']} c={c['cool']}",
                flush=True,
            )

    show("BEST SCORE", candidates)
    show("60d GREEN", green60 if green60 else [])
    show("BEST 60d among 14+30 green", dual)
    if green90:
        show("90d GREEN", green90)

    if green60:
        green60.sort(key=lambda x: x["30d"]["pnl"] + x["60d"]["pnl"], reverse=True)
        best = green60[0]
    elif dual:
        best = dual[0]
    else:
        best = candidates[0] if candidates else None

    report = {
        "equity0": EQ,
        "goal": "多窗口不亏 + 放大盈利",
        "n_candidates": len(candidates),
        "n_green60": len(green60),
        "n_green90": len(green90),
        "top_score": [slim(c) for c in candidates[:25]],
        "green60": [slim(c) for c in green60[:20]],
        "green90": [slim(c) for c in green90[:10]],
        "best_60d_among_dual": [slim(c) for c in dual[:15]],
        "recommend": slim(best),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if best:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_avg_amplify_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "params": {
                        "bias": best["bias"],
                        "soft_tp": best["soft_tp"],
                        "tp_pts": best["tp_pts"],
                        "add_pts": best["add_pts"],
                        "sl_pts": best["sl_pts"],
                        "max_adds": best["max_adds"],
                        "max_hold": best["max_hold"],
                        "cool": best["cool"],
                        "m1": best["m1"],
                        "fee_assume": 0.0002,
                        "ctVal": 0.001,
                        "lever": 10,
                    },
                    "backtest": {
                        "14d": best["14d"],
                        "30d": best["30d"],
                        "60d": best["60d"],
                        "90d": best["90d"],
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("wrote", REC, flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
