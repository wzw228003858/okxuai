#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU focused: session + trail trend + Asian-range breakout on 15m/1m."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import search_xau_native as base  # noqa: E402
from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_native.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

CT = 0.001
EQ = 500.0
FEE = 0.0002
base.CT = CT


def utc_hour(ts_ms: int) -> int:
    return (ts_ms // 1000) % 86400 // 3600


def make_session_trend(candles, *, hours, tp_atr, sl_atr, adx_min, trail=False):
    o, h, l, c = base.prep(candles)
    atr = base.atr_series(h, l, c, 14)
    ef, es = _ema(c, 8), _ema(c, 21)
    bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")
    lo_h, hi_h = hours

    def signal_fn(i, rows):
        if i < 80 or atr[i] < 1.5:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if not (lo_h <= hr < hi_h):
            return None
        b = bias.get(ts, "flat")
        if b not in ("buy", "sell"):
            return None
        entry = float(rows[i + 1][1])
        if b == "buy" and ef[i] > es[i] and c[i] > c[i - 1]:
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * (tp_atr if not trail else tp_atr * 5)
            tr = entry - atr[i] * sl_atr if trail else None
            return ("buy", entry, sl, tp, tr)
        if b == "sell" and ef[i] < es[i] and c[i] < c[i - 1]:
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * (tp_atr if not trail else tp_atr * 5)
            tr = entry + atr[i] * sl_atr if trail else None
            return ("sell", entry, sl, tp, tr)
        return None

    return signal_fn


def make_asian_brk(candles, *, tp_atr, sl_atr):
    """Break Asian range (UTC 0-7 high/low) during London 7-12."""
    o, h, l, c = base.prep(candles)
    atr = base.atr_series(h, l, c, 14)

    def signal_fn(i, rows):
        if i < 60 or atr[i] < 1.5:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < 7 or hr >= 12:
            return None
        # look back same day asian bars
        day0 = ts // 86400000 * 86400000
        asian_h, asian_l = None, None
        j = i
        while j >= 0 and int(rows[j][0]) >= day0:
            hj = utc_hour(int(rows[j][0]))
            if 0 <= hj < 7:
                pxh, pxl = float(rows[j][2]), float(rows[j][3])
                asian_h = pxh if asian_h is None else max(asian_h, pxh)
                asian_l = pxl if asian_l is None else min(asian_l, pxl)
            j -= 1
            if i - j > 500:
                break
        if asian_h is None or asian_l is None or asian_h - asian_l < 3:
            return None
        entry = float(rows[i + 1][1])
        # breakout
        if c[i] > asian_h and c[i - 1] <= asian_h:
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * tp_atr
            return ("buy", entry, sl, tp, None)
        if c[i] < asian_l and c[i - 1] >= asian_l:
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * tp_atr
            return ("sell", entry, sl, tp, None)
        return None

    return signal_fn


def make_asym_trend(candles, *, rr, sl_atr, adx_min):
    """Trend with RR asymmetry, chop filtered, pullback to EMA."""
    o, h, l, c = base.prep(candles)
    atr = base.atr_series(h, l, c, 14)
    ef, es = _ema(c, 8), _ema(c, 21)
    bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")

    def signal_fn(i, rows):
        if i < 80 or atr[i] < 1.5:
            return None
        b = bias.get(int(rows[i][0]), "flat")
        if b not in ("buy", "sell"):
            return None
        entry = float(rows[i + 1][1])
        risk = atr[i] * sl_atr
        if b == "buy" and ef[i] >= es[i] and l[i] <= ef[i] <= h[i]:
            return ("buy", entry, entry - risk, entry + risk * rr, None)
        if b == "sell" and ef[i] <= es[i] and l[i] <= ef[i] <= h[i]:
            return ("sell", entry, entry + risk, entry - risk * rr, None)
        return None

    return signal_fn


def eval_windows(windows, maker, sim_kw):
    out = {}
    for k, rows in windows.items():
        out[k] = base.sim(rows, signal_fn=maker(rows), **sim_kw)
    return out


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": all_rows[-(14 * 1440) :],
        "30d": all_rows[-(30 * 1440) :],
        "60d": all_rows[-(60 * 1440) :],
        "90d": all_rows[-min(len(all_rows), 90 * 1440) :],
    }
    print(f"focused XAU search eq={EQ}", flush=True)

    configs = []
    # session London/NY
    for hours in ((7, 16), (12, 21), (7, 21), (8, 17)):
        for tp, sl in ((2.0, 1.0), (2.5, 1.0), (3.0, 1.2), (1.5, 0.8)):
            for adx in (18, 22, 25):
                for hold, cool in ((120, 10), (180, 15), (240, 20)):
                    for trail in (False, True):
                        configs.append(
                            (
                                f"sess{hours[0]}-{hours[1]}_tp{tp}_sl{sl}_adx{adx}_tr{int(trail)}_h{hold}",
                                lambda r, hours=hours, tp=tp, sl=sl, adx=adx, trail=trail: make_session_trend(
                                    r, hours=hours, tp_atr=tp, sl_atr=sl, adx_min=adx, trail=trail
                                ),
                                dict(max_hold=hold, cool=cool, risk_frac=0.015),
                            )
                        )

    # asian breakout
    for tp, sl in ((2.0, 1.0), (2.5, 1.0), (3.0, 1.2), (1.8, 0.9)):
        for hold, cool in ((90, 15), (150, 20), (240, 30)):
            configs.append(
                (
                    f"asian_tp{tp}_sl{sl}_h{hold}",
                    lambda r, tp=tp, sl=sl: make_asian_brk(r, tp_atr=tp, sl_atr=sl),
                    dict(max_hold=hold, cool=cool, risk_frac=0.015),
                )
            )

    # asym pullback RR
    for rr in (2.0, 2.5, 3.0, 3.5):
        for sl_atr in (0.8, 1.0, 1.2):
            for adx in (20, 25):
                for hold, cool in ((150, 12), (240, 20)):
                    configs.append(
                        (
                            f"asym_rr{rr}_sl{sl_atr}_adx{adx}_h{hold}",
                            lambda r, rr=rr, sl_atr=sl_atr, adx=adx: make_asym_trend(
                                r, rr=rr, sl_atr=sl_atr, adx_min=adx
                            ),
                            dict(max_hold=hold, cool=cool, risk_frac=0.015),
                        )
                    )

    print("configs", len(configs), flush=True)
    hits60, dual, top = [], [], []
    for i, (name, maker, skw) in enumerate(configs, 1):
        try:
            w30 = base.sim(windows["30d"], signal_fn=maker(windows["30d"]), **skw)
        except Exception as e:
            continue
        if w30["pnl"] <= 0 or w30["n"] < 10:
            if i % 40 == 0:
                print(f"... {i}/{len(configs)} h60={len(hits60)}", flush=True)
            continue
        try:
            w14 = base.sim(windows["14d"], signal_fn=maker(windows["14d"]), **skw)
            w60 = base.sim(windows["60d"], signal_fn=maker(windows["60d"]), **skw)
            w90 = base.sim(windows["90d"], signal_fn=maker(windows["90d"]), **skw)
        except Exception:
            continue
        row = {"name": name, "sim_kw": skw, "14d": w14, "30d": w30, "60d": w60, "90d": w90}
        row["all60"] = w14["pnl"] > 0 and w30["pnl"] > 0 and w60["pnl"] > 0
        row["all90"] = row["all60"] and w90["pnl"] > 0
        score = w30["pnl"] * 1.3 + w14["pnl"] + w60["pnl"] * (1.0 if w60["pnl"] > 0 else 0.2)
        row["score"] = round(score, 2)
        if w14["pnl"] > 0 and w30["pnl"] > 0:
            dual.append(row)
        if row["all60"]:
            hits60.append(row)
        top.append(row)
        if i % 40 == 0:
            print(f"... {i}/{len(configs)} h60={len(hits60)} dual={len(dual)}", flush=True)

    hits60.sort(key=lambda x: x["30d"]["pnl"] + x["60d"]["pnl"], reverse=True)
    dual.sort(key=lambda x: (x["60d"]["pnl"], x["30d"]["pnl"]), reverse=True)
    top.sort(key=lambda x: x["score"], reverse=True)

    def show(t, rows, n=15):
        print(f"\n=== {t} ({len(rows)}) ===", flush=True)
        for r in rows[:n]:
            print(
                f"14={r['14d']['pnl']:7.1f}(/d{r['14d']['per_day']:.1f}) "
                f"30={r['30d']['pnl']:7.1f}(/d{r['30d']['per_day']:.1f}) "
                f"60={r['60d']['pnl']:7.1f}(/d{r['60d']['per_day']:.1f}) "
                f"90={r['90d']['pnl']:7.1f}  {r['name']}",
                flush=True,
            )

    show("60 ALL GREEN", hits60)
    show("BEST 60 among dual", dual)
    show("TOP by score", top)

    best = hits60[0] if hits60 else (dual[0] if dual else None)
    report = {
        "equity0": EQ,
        "n_green60": len(hits60),
        "n_dual": len(dual),
        "green60": hits60[:25],
        "dual": dual[:25],
        "top": top[:25],
        "recommend": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if best:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_native_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "strategy": best["name"],
                    "sim_kw": best["sim_kw"],
                    "backtest": {k: best[k] for k in ("14d", "30d", "60d", "90d")},
                    "fee_assume": FEE,
                    "ctVal": CT,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("RECOMMEND", best["name"], flush=True)
    else:
        print("NO robust candidate", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
