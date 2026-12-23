#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU-native strategy search: multi-window no-loss + amplify (500U).

Families:
1) atr_trend   — HTF bias + ATR TP/SL (no martingale)
2) bb_fade     — Bollinger fade in range (ADX low)
3) brk_trail   — Donchian breakout + ATR trail
4) rsi_rev     — RSI reverse with ATR stops
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_native.json"
REC = ROOT / "runs" / "recommend_xau_native.json"

CT = 0.001
EQ = 500.0
FEE = 0.0002  # maker


def atr_series(h, l, c, n=14):
    out = [0.0] * len(c)
    if len(c) < n + 1:
        return out
    trs = [h[0] - l[0]]
    for i in range(1, len(c)):
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    a = sum(trs[1 : n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out


def bb(c, n=20, k=2.0):
    mid, up, dn = [0.0] * len(c), [0.0] * len(c), [0.0] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1 : i + 1]
        m = sum(w) / n
        var = sum((x - m) ** 2 for x in w) / n
        s = math.sqrt(var)
        mid[i], up[i], dn[i] = m, m + k * s, m - k * s
    return mid, up, dn


def rsi(c, n=14):
    return cmp._rsi(c, n)


@dataclass
class Pos:
    side: str
    entry: float
    sz: float
    sl: float
    tp: float
    trail: float | None = None


def sim(
    candles: list,
    *,
    signal_fn,
    equity0: float = EQ,
    fee: float = FEE,
    risk_frac: float = 0.01,
    lever: float = 10.0,
    max_hold: int = 180,
    cool: int = 5,
    margin_cap: float = 0.2,
) -> dict:
    eq = equity0
    cool_left = 0
    trades = []
    i = 80
    peak = eq
    max_dd = 0.0
    pos: Pos | None = None
    held = 0

    # precompute arrays once per call via signal_fn closure usually
    while i < len(candles) - 2:
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue

        bar = candles[i]
        hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])

        if pos is not None:
            held += 1
            exit_px = None
            why = None
            # trail: keep stop as trailing level stored in trail
            if pos.trail is not None:
                if pos.side == "buy":
                    pos.trail = max(pos.trail, hi - (pos.entry - pos.sl))  # distance from original sl
                else:
                    dist = pos.sl - pos.entry
                    pos.trail = min(pos.trail, lo + dist)

            stop = pos.trail if pos.trail is not None else pos.sl
            if pos.side == "buy":
                if hi >= pos.tp:
                    exit_px, why = pos.tp, "tp"
                elif lo <= stop:
                    exit_px, why = stop, "sl"
            else:
                if lo <= pos.tp:
                    exit_px, why = pos.tp, "tp"
                elif hi >= stop:
                    exit_px, why = stop, "sl"

            if exit_px is None and held >= max_hold:
                exit_px, why = cl, "time"

            if exit_px is not None:
                fee_out = pos.sz * CT * exit_px * fee
                # entry fee already counted
                raw = ((exit_px - pos.entry) if pos.side == "buy" else (pos.entry - exit_px)) * CT * pos.sz
                # reconstruct entry fee approx
                fee_in = pos.sz * CT * pos.entry * fee
                pnl = raw - fee_in - fee_out
                eq += pnl
                peak = max(peak, eq)
                max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
                trades.append({"pnl": pnl, "why": why, "side": pos.side})
                pos = None
                held = 0
                cool_left = cool
                i += 1
                continue
            i += 1
            continue

        # flat -> signal
        sig = signal_fn(i, candles)
        if not sig:
            i += 1
            continue
        side, entry, sl, tp, trail = sig
        if entry <= 0:
            i += 1
            continue
        sl_pts = abs(entry - sl)
        sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=entry,
                sl_pts=max(sl_pts, 2.0),
                risk_frac=risk_frac,
                lever=lever,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap,
            )
        )
        pos = Pos(side=side, entry=entry, sz=sz, sl=sl, tp=tp, trail=trail)
        held = 0
        i += 1

    # flatten
    if pos is not None:
        cl = float(candles[-1][4])
        fee_out = pos.sz * CT * cl * fee
        fee_in = pos.sz * CT * pos.entry * fee
        raw = ((cl - pos.entry) if pos.side == "buy" else (pos.entry - cl)) * CT * pos.sz
        pnl = raw - fee_in - fee_out
        eq += pnl
        trades.append({"pnl": pnl, "why": "eof", "side": pos.side})

    n = len(trades)
    days = max(len(candles) / 1440.0, 1e-9)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    return {
        "n": n,
        "per_day": round(n / days, 2),
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(sum(t["pnl"] for t in trades), 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "equity1": round(eq, 2),
    }


def prep(candles):
    o = [float(c[1]) for c in candles]
    h = [float(c[2]) for c in candles]
    l = [float(c[3]) for c in candles]
    c = [float(c[4]) for c in candles]
    return o, h, l, c


def make_atr_trend(candles, *, tf_min, adx_min, tp_atr, sl_atr, use_pullback):
    o, h, l, c = prep(candles)
    atr = atr_series(h, l, c, 14)
    ef, es = _ema(c, 8), _ema(c, 21)
    # HTF bias from cmp
    if tf_min == 5:
        bias = cmp.bias_ema_regime_skip_chop(candles, 5, adx_min=adx_min, mode="flat")
    elif tf_min == 15:
        bias = cmp.bias_ema_regime_skip_chop(candles, 15, adx_min=adx_min, mode="flat")
    else:
        bias = cmp.bias_ema_regime(candles, 60)

    def signal_fn(i, _candles):
        if i < 60 or atr[i] < 1.0:
            return None
        ts = int(_candles[i][0])
        b = bias.get(ts, "flat")
        if b not in ("buy", "sell"):
            return None
        # 1m confirm
        if b == "buy":
            if not (ef[i] > es[i] and c[i] >= c[i - 1]):
                return None
            if use_pullback and c[i] > ef[i] + atr[i] * 0.3:
                return None  # too extended
            entry = float(_candles[i + 1][1])
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * tp_atr
            return ("buy", entry, sl, tp, None)
        else:
            if not (ef[i] < es[i] and c[i] <= c[i - 1]):
                return None
            if use_pullback and c[i] < ef[i] - atr[i] * 0.3:
                return None
            entry = float(_candles[i + 1][1])
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * tp_atr
            return ("sell", entry, sl, tp, None)

    return signal_fn


def make_bb_fade(candles, *, adx_max, tp_atr, sl_atr, bb_n=20):
    o, h, l, c = prep(candles)
    atr = atr_series(h, l, c, 14)
    mid, up, dn = bb(c, bb_n, 2.0)
    adx = cmp._adx(h, l, c, 14)

    def signal_fn(i, _candles):
        if i < 40 or atr[i] < 1.0 or adx[i] <= 0:
            return None
        if adx[i] > adx_max:
            return None  # only fade in range
        entry = float(_candles[i + 1][1])
        # touch lower band -> buy
        if l[i] <= dn[i] and c[i] > dn[i]:
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * tp_atr
            return ("buy", entry, sl, tp, None)
        if h[i] >= up[i] and c[i] < up[i]:
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * tp_atr
            return ("sell", entry, sl, tp, None)
        return None

    return signal_fn


def make_brk(candles, *, don=20, tp_atr, sl_atr, trail_atr=None):
    o, h, l, c = prep(candles)
    atr = atr_series(h, l, c, 14)

    def signal_fn(i, _candles):
        if i < don + 5 or atr[i] < 1.0:
            return None
        hh = max(h[i - don : i])
        ll = min(l[i - don : i])
        entry = float(_candles[i + 1][1])
        if c[i] > hh and c[i - 1] <= hh:
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * tp_atr
            return ("buy", entry, sl, tp, None)
        if c[i] < ll and c[i - 1] >= ll:
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * tp_atr
            return ("sell", entry, sl, tp, None)
        return None

    return signal_fn


def make_rsi_rev(candles, *, lo=30, hi=70, tp_atr, sl_atr, trend_filter=False):
    o, h, l, c = prep(candles)
    atr = atr_series(h, l, c, 14)
    r = rsi(c, 14)
    ef, es = _ema(c, 8), _ema(c, 21)

    def signal_fn(i, _candles):
        if i < 40 or atr[i] < 1.0:
            return None
        entry = float(_candles[i + 1][1])
        if r[i] <= lo:
            if trend_filter and ef[i] < es[i]:
                return None
            sl = entry - atr[i] * sl_atr
            tp = entry + atr[i] * tp_atr
            return ("buy", entry, sl, tp, None)
        if r[i] >= hi:
            if trend_filter and ef[i] > es[i]:
                return None
            sl = entry + atr[i] * sl_atr
            tp = entry - atr[i] * tp_atr
            return ("sell", entry, sl, tp, None)
        return None

    return signal_fn


def eval_all(windows, maker):
    res = {}
    for name, rows in windows.items():
        res[name] = sim(rows, signal_fn=maker(rows))
    return res


def main() -> int:
    all_rows = json.loads(CACHE.read_text(encoding="utf-8"))
    windows = {
        "14d": all_rows[-(14 * 1440) :],
        "30d": all_rows[-(30 * 1440) :],
        "60d": all_rows[-(60 * 1440) :],
        "90d": all_rows[-min(len(all_rows), 90 * 1440) :],
    }
    print(f"XAU native search equity={EQ} bars={len(all_rows)} px={all_rows[-1][4]}", flush=True)

    configs = []

    # atr trend — tighter grid
    for tf in (5, 15):
        for adx_min in (20, 25):
            for tp_atr, sl_atr in ((1.5, 1.0), (2.0, 1.0), (2.5, 1.2), (1.8, 0.9)):
                for pb in (True, False):
                    for hold, cool in ((120, 8), (180, 12)):
                        configs.append(
                            (
                                f"trend_tf{tf}_adx{adx_min}_tp{tp_atr}_sl{sl_atr}_pb{int(pb)}_h{hold}",
                                lambda rows, tf=tf, adx_min=adx_min, tp_atr=tp_atr, sl_atr=sl_atr, pb=pb: make_atr_trend(
                                    rows, tf_min=tf, adx_min=adx_min, tp_atr=tp_atr, sl_atr=sl_atr, use_pullback=pb
                                ),
                                dict(max_hold=hold, cool=cool, risk_frac=0.012),
                            )
                        )

    # bb fade
    for adx_max in (18, 22):
        for tp_atr, sl_atr in ((1.2, 0.9), (1.8, 1.0), (2.2, 1.2)):
            for hold, cool in ((60, 5), (120, 10)):
                configs.append(
                    (
                        f"bb_adx{adx_max}_tp{tp_atr}_sl{sl_atr}_h{hold}",
                        lambda rows, adx_max=adx_max, tp_atr=tp_atr, sl_atr=sl_atr: make_bb_fade(
                            rows, adx_max=adx_max, tp_atr=tp_atr, sl_atr=sl_atr
                        ),
                        dict(max_hold=hold, cool=cool, risk_frac=0.01),
                    )
                )

    # breakout
    for don in (20, 30):
        for tp_atr, sl_atr in ((1.5, 1.0), (2.0, 1.0), (2.5, 1.2)):
            for hold, cool in ((120, 12), (200, 20)):
                configs.append(
                    (
                        f"brk_d{don}_tp{tp_atr}_sl{sl_atr}_h{hold}",
                        lambda rows, don=don, tp_atr=tp_atr, sl_atr=sl_atr: make_brk(
                            rows, don=don, tp_atr=tp_atr, sl_atr=sl_atr
                        ),
                        dict(max_hold=hold, cool=cool, risk_frac=0.012),
                    )
                )

    # rsi
    for lo, hi in ((25, 75), (30, 70)):
        for tp_atr, sl_atr in ((1.5, 1.0), (2.0, 1.2)):
            for tf in (False, True):
                for hold, cool in ((90, 10), (150, 15)):
                    configs.append(
                        (
                            f"rsi_{lo}_{hi}_tp{tp_atr}_sl{sl_atr}_tf{int(tf)}_h{hold}",
                            lambda rows, lo=lo, hi=hi, tp_atr=tp_atr, sl_atr=sl_atr, tf=tf: make_rsi_rev(
                                rows, lo=lo, hi=hi, tp_atr=tp_atr, sl_atr=sl_atr, trend_filter=tf
                            ),
                            dict(max_hold=hold, cool=cool, risk_frac=0.01),
                        )
                    )

    print(f"configs={len(configs)}", flush=True)
    hits60, hits_dual, all_pos30 = [], [], []
    tested = 0

    for name, maker_fn, sim_kw in configs:
        tested += 1
        # screen 30d
        try:
            sig30 = maker_fn(windows["30d"])
            w30 = sim(windows["30d"], signal_fn=sig30, **sim_kw)
        except Exception:
            continue
        if w30["pnl"] < 5:
            if tested % 50 == 0:
                print(f"... {tested}/{len(configs)} h60={len(hits60)}", flush=True)
            continue
        if w30["n"] < 20:  # too few
            continue

        try:
            w14 = sim(windows["14d"], signal_fn=maker_fn(windows["14d"]), **sim_kw)
            w60 = sim(windows["60d"], signal_fn=maker_fn(windows["60d"]), **sim_kw)
            w90 = sim(windows["90d"], signal_fn=maker_fn(windows["90d"]), **sim_kw)
        except Exception:
            continue

        row = {"name": name, "sim_kw": sim_kw, "14d": w14, "30d": w30, "60d": w60, "90d": w90}
        row["all60"] = w14["pnl"] > 0 and w30["pnl"] > 0 and w60["pnl"] > 0
        row["all90"] = row["all60"] and w90["pnl"] > 0
        score = w30["pnl"] * 1.2 + w14["pnl"]
        score += w60["pnl"] * (1.0 if w60["pnl"] > 0 else 0.25)
        score += w90["pnl"] * (0.5 if w90["pnl"] > 0 else 0.1)
        row["score"] = round(score, 2)

        if w14["pnl"] > 0 and w30["pnl"] > 0:
            hits_dual.append(row)
        if row["all60"]:
            hits60.append(row)
        if w30["pnl"] > 0:
            all_pos30.append(row)

        if tested % 50 == 0:
            print(f"... {tested}/{len(configs)} h60={len(hits60)} dual={len(hits_dual)}", flush=True)

    hits60.sort(key=lambda x: x["30d"]["pnl"] + x["60d"]["pnl"], reverse=True)
    hits_dual.sort(key=lambda x: (x["60d"]["pnl"], x["30d"]["pnl"]), reverse=True)
    all_pos30.sort(key=lambda x: x["score"], reverse=True)

    def show(title, rows, n=15):
        print(f"\n=== {title} ({len(rows)}) ===", flush=True)
        for r in rows[:n]:
            print(
                f"sc={r['score']:7.1f} 14={r['14d']['pnl']:7.1f}(/d{r['14d']['per_day']:.1f}) "
                f"30={r['30d']['pnl']:7.1f}(/d{r['30d']['per_day']:.1f}) "
                f"60={r['60d']['pnl']:7.1f}(/d{r['60d']['per_day']:.1f}) "
                f"90={r['90d']['pnl']:7.1f}  {r['name']}",
                flush=True,
            )

    show("60d ALL GREEN", hits60)
    show("BEST 60 among 14+30 green", hits_dual)
    show("TOP SCORE", all_pos30)

    best = hits60[0] if hits60 else (hits_dual[0] if hits_dual else None)
    report = {
        "equity0": EQ,
        "ctVal": CT,
        "fee": FEE,
        "n_configs": len(configs),
        "n_green60": len(hits60),
        "n_dual": len(hits_dual),
        "green60": hits60[:20],
        "dual_best60": hits_dual[:20],
        "top_score": all_pos30[:20],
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
                    "backtest": {
                        "14d": best["14d"],
                        "30d": best["30d"],
                        "60d": best["60d"],
                        "90d": best["90d"],
                    },
                    "note": "XAU原生ATR策略；Maker费率假设",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("RECOMMEND:", best["name"], flush=True)
        print("wrote", REC, flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
