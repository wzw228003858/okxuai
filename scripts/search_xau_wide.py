#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU wide-stop search — fee-aware (SL must dominate round-trip fees).

At XAU≈4300 maker 2bps RT ≈ 1.72 pts. SL < ~15 pts → fees eat expectancy.
Uses absolute pts and/or 15m ATR multiples (>= ~3x).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import search_xau_native as base  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_native.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

EQ = 500.0
FEE = 0.0002
CT = 0.001
base.CT = CT


def utc_hour(ts_ms: int) -> int:
    return (ts_ms // 1000) % 86400 // 3600


def atr15_map(candles):
    """Map each 1m ts -> latest 15m ATR."""
    keys, o, h, l, c = cmp.aggregate_ohlc(candles, 15 * 60 * 1000)
    atr = base.atr_series(h, l, c, 14)
    m = {}
    for i, k in enumerate(keys):
        m[k] = atr[i]
    # forward-fill onto 1m
    out = {}
    last = 5.0
    for row in candles:
        ts = int(row[0])
        bucket = ts // (15 * 60 * 1000) * (15 * 60 * 1000)
        if bucket in m and m[bucket] > 0:
            last = m[bucket]
        out[ts] = last
    return out


def make_htf_pullback(candles, *, sl_pts, rr, adx_min, hours, long_only=False, short_only=False):
    o, h, l, c = base.prep(candles)
    ef, es = _ema(c, 8), _ema(c, 21)
    bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")
    lo_h, hi_h = hours

    def signal_fn(i, rows):
        if i < 80:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if not (lo_h <= hr < hi_h):
            return None
        b = bias.get(ts, "flat")
        if long_only and b != "buy":
            return None
        if short_only and b != "sell":
            return None
        if b not in ("buy", "sell"):
            return None
        entry = float(rows[i + 1][1])
        risk = float(sl_pts)
        # pullback: price touches fast EMA
        if b == "buy" and ef[i] >= es[i] and l[i] <= ef[i] <= h[i]:
            return ("buy", entry, entry - risk, entry + risk * rr, None)
        if b == "sell" and ef[i] <= es[i] and l[i] <= ef[i] <= h[i]:
            return ("sell", entry, entry + risk, entry - risk * rr, None)
        return None

    return signal_fn


def make_atr15_trend(candles, *, sl_atr, rr, adx_min, hours, trail=False):
    o, h, l, c = base.prep(candles)
    ef, es = _ema(c, 8), _ema(c, 21)
    a15 = atr15_map(candles)
    bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")
    lo_h, hi_h = hours

    def signal_fn(i, rows):
        if i < 80:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if not (lo_h <= hr < hi_h):
            return None
        b = bias.get(ts, "flat")
        if b not in ("buy", "sell"):
            return None
        atr = max(a15.get(ts, 5.0), 4.0)
        risk = atr * sl_atr
        if risk < 12:  # fee floor
            risk = 12.0
        entry = float(rows[i + 1][1])
        if b == "buy" and ef[i] > es[i] and c[i] > c[i - 1]:
            sl = entry - risk
            tp = entry + risk * (rr if not trail else rr * 4)
            tr = entry - risk if trail else None
            return ("buy", entry, sl, tp, tr)
        if b == "sell" and ef[i] < es[i] and c[i] < c[i - 1]:
            sl = entry + risk
            tp = entry - risk * (rr if not trail else rr * 4)
            tr = entry + risk if trail else None
            return ("sell", entry, sl, tp, tr)
        return None

    return signal_fn


def make_bb_fade_wide(candles, *, sl_pts, tp_pts, adx_max, hours):
    o, h, l, c = base.prep(candles)
    mid, up, dn = base.bb(c, 20, 2.0)
    # use 15m ADX via chop skip inverted: only trade when chop
    bias_trend = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_max, mode="flat")
    lo_h, hi_h = hours

    def signal_fn(i, rows):
        if i < 40 or mid[i] == 0:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if not (lo_h <= hr < hi_h):
            return None
        # skip when trending (bias not flat means ADX high enough for trend)
        if bias_trend.get(ts, "flat") in ("buy", "sell"):
            return None
        entry = float(rows[i + 1][1])
        if c[i] <= dn[i] and c[i - 1] > dn[i - 1]:
            return ("buy", entry, entry - sl_pts, entry + tp_pts, None)
        if c[i] >= up[i] and c[i - 1] < up[i - 1]:
            return ("sell", entry, entry + sl_pts, entry - tp_pts, None)
        return None

    return signal_fn


def make_donchian_wide(candles, *, n, sl_pts, rr, hours):
    o, h, l, c = base.prep(candles)
    lo_h, hi_h = hours

    def signal_fn(i, rows):
        if i < n + 5:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if not (lo_h <= hr < hi_h):
            return None
        hh = max(h[i - n : i])
        ll = min(l[i - n : i])
        entry = float(rows[i + 1][1])
        if c[i] > hh and c[i - 1] <= hh:
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < ll and c[i - 1] >= ll:
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def make_london_orb(candles, *, sl_pts, rr, orb_end=8):
    """Break first hour London range (UTC 7-8), trade 8-16."""
    o, h, l, c = base.prep(candles)

    def signal_fn(i, rows):
        if i < 120:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < orb_end or hr >= 16:
            return None
        day0 = ts // 86400000 * 86400000
        orb_h, orb_l = None, None
        j = i
        while j >= 0 and int(rows[j][0]) >= day0:
            hj = utc_hour(int(rows[j][0]))
            if 7 <= hj < orb_end:
                pxh, pxl = float(rows[j][2]), float(rows[j][3])
                orb_h = pxh if orb_h is None else max(orb_h, pxh)
                orb_l = pxl if orb_l is None else min(orb_l, pxl)
            j -= 1
            if i - j > 600:
                break
        if orb_h is None or orb_l is None or orb_h - orb_l < 2:
            return None
        entry = float(rows[i + 1][1])
        # only first break of day: use close cross
        if c[i] > orb_h and c[i - 1] <= orb_h:
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < orb_l and c[i - 1] >= orb_l:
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
    print(f"wide-stop XAU search eq={EQ} fee={FEE}", flush=True)

    configs = []
    sessions = ((7, 21), (7, 16), (12, 21))

    # absolute-pt HTF pullback (fee-aware SL)
    for sl in (15, 20, 25, 35):
        for rr in (1.8, 2.2, 2.8):
            for adx in (18, 22):
                for hours in sessions:
                    for hold, cool in ((240, 20), (360, 30)):
                        for mode in ("both", "long"):
                            name = f"pb_sl{sl}_rr{rr}_adx{adx}_{hours[0]}-{hours[1]}_h{hold}_{mode}"
                            configs.append(
                                (
                                    name,
                                    lambda r, sl=sl, rr=rr, adx=adx, hours=hours, mode=mode: make_htf_pullback(
                                        r,
                                        sl_pts=sl,
                                        rr=rr,
                                        adx_min=adx,
                                        hours=hours,
                                        long_only=mode == "long",
                                        short_only=False,
                                    ),
                                    dict(max_hold=hold, cool=cool, risk_frac=0.012),
                                )
                            )

    # 15m ATR trend
    for sl_atr in (2.5, 3.5, 4.5):
        for rr in (2.0, 2.5):
            for adx in (20, 25):
                for hours in ((7, 21), (7, 16)):
                    for trail in (False, True):
                        configs.append(
                            (
                                f"a15_sl{sl_atr}_rr{rr}_adx{adx}_{hours[0]}-{hours[1]}_tr{int(trail)}",
                                lambda r, sl_atr=sl_atr, rr=rr, adx=adx, hours=hours, trail=trail: make_atr15_trend(
                                    r, sl_atr=sl_atr, rr=rr, adx_min=adx, hours=hours, trail=trail
                                ),
                                dict(max_hold=300, cool=25, risk_frac=0.012),
                            )
                        )

    # BB fade wide
    for sl, tp in ((18, 22), (20, 30), (25, 40), (22, 22)):
        for adx_max in (18, 22):
            for hours in ((0, 7), (7, 16), (0, 24)):
                configs.append(
                    (
                        f"bb_sl{sl}_tp{tp}_adx{adx_max}_{hours[0]}-{hours[1]}",
                        lambda r, sl=sl, tp=tp, adx_max=adx_max, hours=hours: make_bb_fade_wide(
                            r, sl_pts=sl, tp_pts=tp, adx_max=adx_max, hours=hours
                        ),
                        dict(max_hold=150, cool=20, risk_frac=0.01),
                    )
                )

    # Donchian
    for n in (45, 90):
        for sl in (20, 30):
            for rr in (2.0, 2.8):
                for hours in ((7, 21), (0, 24)):
                    configs.append(
                        (
                            f"don_n{n}_sl{sl}_rr{rr}_{hours[0]}-{hours[1]}",
                            lambda r, n=n, sl=sl, rr=rr, hours=hours: make_donchian_wide(
                                r, n=n, sl_pts=sl, rr=rr, hours=hours
                            ),
                            dict(max_hold=300, cool=30, risk_frac=0.012),
                        )
                    )

    # London ORB
    for sl in (20, 30, 40):
        for rr in (2.0, 2.5, 3.0):
            configs.append(
                (
                    f"orb_sl{sl}_rr{rr}",
                    lambda r, sl=sl, rr=rr: make_london_orb(r, sl_pts=sl, rr=rr),
                    dict(max_hold=240, cool=40, risk_frac=0.012),
                )
            )

    print("configs", len(configs), flush=True)
    hits60, dual, near, top = [], [], [], []

    for i, (name, maker, skw) in enumerate(configs, 1):
        try:
            w30 = base.sim(windows["30d"], signal_fn=maker(windows["30d"]), **skw)
        except Exception:
            continue
        if w30["n"] < 5:
            if i % 100 == 0:
                print(f"... {i}/{len(configs)} h60={len(hits60)} dual={len(dual)}", flush=True)
            continue
        # loose screen: keep if not catastrophic
        if w30["pnl"] < -15:
            if i % 100 == 0:
                print(f"... {i}/{len(configs)} h60={len(hits60)} dual={len(dual)}", flush=True)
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
        row["score"] = round(
            w30["pnl"] * 1.2
            + w14["pnl"]
            + (w60["pnl"] if w60["pnl"] > 0 else w60["pnl"] * 0.3)
            + (0.2 * w90["pnl"] if w90["pnl"] > 0 else 0),
            2,
        )
        if w14["pnl"] > 0 and w30["pnl"] > 0:
            dual.append(row)
        if row["all60"]:
            hits60.append(row)
        # near: 60d not too red
        if w14["pnl"] > 0 and w30["pnl"] > 0 and w60["pnl"] > -20:
            near.append(row)
        top.append(row)
        if i % 100 == 0:
            print(
                f"... {i}/{len(configs)} h60={len(hits60)} dual={len(dual)} near={len(near)}",
                flush=True,
            )

    hits60.sort(key=lambda x: x["30d"]["pnl"] + x["60d"]["pnl"] + 0.5 * x["90d"]["pnl"], reverse=True)
    dual.sort(key=lambda x: (x["60d"]["pnl"], x["30d"]["pnl"]), reverse=True)
    near.sort(key=lambda x: x["60d"]["pnl"], reverse=True)
    top.sort(key=lambda x: x["score"], reverse=True)

    def show(t, rows, n=20):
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
    show("NEAR (dual + 60>-20)", near)
    show("BEST dual by 60d", dual)
    show("TOP score", top)

    best = hits60[0] if hits60 else None
    report = {
        "equity0": EQ,
        "n_green60": len(hits60),
        "n_dual": len(dual),
        "n_near": len(near),
        "green60": hits60[:30],
        "near": near[:30],
        "dual": dual[:30],
        "top": top[:30],
        "recommend": best,
        "note": "fee-aware wide stops; require SL>=~15pts on XAU",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if best:
        REC.write_text(
            json.dumps(
                {
                    "name": "xau_native_wide_500",
                    "inst_id": "XAU-USDT-SWAP",
                    "equity0": EQ,
                    "live": False,
                    "strategy": best["name"],
                    "sim_kw": best["sim_kw"],
                    "backtest": {k: best[k] for k in ("14d", "30d", "60d", "90d")},
                    "fee_assume": FEE,
                    "ctVal": CT,
                    "design": "wide SL (>=15pts) so maker fees << 1R",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("RECOMMEND", best["name"], flush=True)
    else:
        # write best near / least-bad for honesty
        fallback = near[0] if near else (dual[0] if dual else (top[0] if top else None))
        if fallback:
            REC.write_text(
                json.dumps(
                    {
                        "name": "xau_native_wide_500_BEST_EFFORT",
                        "inst_id": "XAU-USDT-SWAP",
                        "equity0": EQ,
                        "live": False,
                        "robust_60_green": False,
                        "strategy": fallback["name"],
                        "sim_kw": fallback["sim_kw"],
                        "backtest": {k: fallback[k] for k in ("14d", "30d", "60d", "90d")},
                        "fee_assume": FEE,
                        "ctVal": CT,
                        "conclusion": "未找到14+30+60全绿；此为最接近候选，勿当稳定放大策略。",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print("BEST EFFORT", fallback["name"], flush=True)
        else:
            print("NO candidate at all", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
