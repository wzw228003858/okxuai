#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare short-term direction indicators on ETH avg strategy (fixed exits)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_eth_avg_slot as bt  # noqa: E402
from okxuai.xau_scalp import _ema  # noqa: E402

OUT = ROOT / "runs" / "backtest_eth_indicator_compare.json"

# Fixed management (best-ish from prior)
bt.ADD_PTS = 10.0
bt.TP_PTS = 5.0
bt.SL_PTS = 20.0
bt.MAX_ADDS = 3
bt.COOL_BARS = 3


def _rsi(closes: list[float], n: int = 14) -> list[float]:
    out = [50.0] * len(closes)
    if len(closes) <= n:
        return out
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def _macd(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef = _ema(closes, fast)
    es = _ema(closes, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = _ema(dif, signal)
    return dif, dea


def aggregate_ohlc(
    candles_1m: list[list[str]], tf_ms: int
) -> tuple[list[int], list[float], list[float], list[float], list[float]]:
    buckets: dict[int, list] = {}
    for c in candles_1m:
        ts = int(c[0])
        k = ts // tf_ms * tf_ms
        o, h, l, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
        if k not in buckets:
            buckets[k] = [o, h, l, cl]
        else:
            b = buckets[k]
            b[1] = max(b[1], h)
            b[2] = min(b[2], l)
            b[3] = cl
    keys = sorted(buckets)
    opens = [buckets[k][0] for k in keys]
    highs = [buckets[k][1] for k in keys]
    lows = [buckets[k][2] for k in keys]
    closes = [buckets[k][3] for k in keys]
    return keys, opens, highs, lows, closes


def aggregate(candles_1m: list[list[str]], tf_ms: int) -> tuple[list[int], list[float]]:
    keys, _o, _h, _l, closes = aggregate_ohlc(candles_1m, tf_ms)
    return keys, closes


def _atr_ohlc(highs: list[float], lows: list[float], closes: list[float], n: int = 14) -> list[float]:
    out = [0.0] * len(closes)
    if len(closes) < 2:
        return out
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    if len(trs) < n:
        return out
    atr = sum(trs[:n]) / n
    out[n - 1] = atr
    for i in range(n, len(trs)):
        atr = (atr * (n - 1) + trs[i]) / n
        out[i] = atr
    return out


def _adx(
    highs: list[float], lows: list[float], closes: list[float], n: int = 14
) -> list[float]:
    """Wilder ADX; 前段填 0。"""
    m = len(closes)
    out = [0.0] * m
    if m < n + 2:
        return out
    plus_dm = [0.0] * m
    minus_dm = [0.0] * m
    tr = [0.0] * m
    for i in range(1, m):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        plus_dm[i] = up if up > dn and up > 0 else 0.0
        minus_dm[i] = dn if dn > up and dn > 0 else 0.0
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    atr = sum(tr[1 : n + 1]) / n
    sm_plus = sum(plus_dm[1 : n + 1]) / n
    sm_minus = sum(minus_dm[1 : n + 1]) / n
    dx_list: list[float] = []
    for i in range(n, m):
        if i > n:
            atr = (atr * (n - 1) + tr[i]) / n
            sm_plus = (sm_plus * (n - 1) + plus_dm[i]) / n
            sm_minus = (sm_minus * (n - 1) + minus_dm[i]) / n
        pdi = 0.0 if atr == 0 else 100.0 * sm_plus / atr
        mdi = 0.0 if atr == 0 else 100.0 * sm_minus / atr
        denom = pdi + mdi
        dx = 0.0 if denom == 0 else 100.0 * abs(pdi - mdi) / denom
        dx_list.append(dx)
        if len(dx_list) == n:
            out[i] = sum(dx_list) / n
        elif len(dx_list) > n:
            out[i] = (out[i - 1] * (n - 1) + dx) / n
    return out


def bias_ema_regime_skip_chop(
    candles_1m: list[list[str]],
    tf_min: int,
    *,
    fast: int = 8,
    slow: int = 21,
    adx_n: int = 14,
    adx_min: float = 22.0,
    ema_sep_atr: float = 0.25,
    mode: str = "flat",
) -> dict[int, str]:
    """金叉后只多/死叉后只空，但横盘时金叉死叉不作数。

    横盘判定（满足任一）：
    - ADX < adx_min
    - |EMA快-慢| / ATR < ema_sep_atr（均线粘合）
    - 近 6 根内交叉 ≥ 2 次（来回抽）

    mode=flat: 横盘期间不开仓；走出横盘后按当前均线方向接上（不靠横盘里的假交叉）
    mode=hold: 横盘期间不翻向，保持上一有效趋势；横盘交叉忽略
    """
    tf_ms = tf_min * 60 * 1000
    keys, _o, highs, lows, closes = aggregate_ohlc(candles_1m, tf_ms)
    if len(closes) < slow + adx_n + 2:
        return {int(c[0]): "flat" for c in candles_1m}

    ef, es = _ema(closes, fast), _ema(closes, slow)
    atr = _atr_ohlc(highs, lows, closes, adx_n)
    adx = _adx(highs, lows, closes, adx_n)

    is_cross = [False] * len(keys)
    for i in range(1, len(keys)):
        prev_up, now_up = ef[i - 1] > es[i - 1], ef[i] > es[i]
        is_cross[i] = prev_up != now_up

    after: dict[int, str] = {}
    bias = "flat"
    was_ranging = True
    for i, k in enumerate(keys):
        if i == 0:
            after[k] = "flat"
            continue
        cross_n = sum(1 for j in range(max(1, i - 5), i + 1) if is_cross[j])
        sep = abs(ef[i] - es[i]) / max(atr[i], 1e-9)
        ranging = (adx[i] > 0 and adx[i] < adx_min) or sep < ema_sep_atr or cross_n >= 2
        # ADX 未热身(0)时，只用均线粘合/交叉密度判断
        if adx[i] == 0:
            ranging = sep < ema_sep_atr or cross_n >= 2

        prev_up, now_up = ef[i - 1] > es[i - 1], ef[i] > es[i]
        golden = (not prev_up) and now_up
        death = prev_up and (not now_up)

        if ranging:
            if mode == "hold" and bias in ("buy", "sell"):
                after[k] = bias
            else:
                after[k] = "flat"
            was_ranging = True
            continue

        # 非横盘：横盘里的交叉一律不作数；只认趋势段内的交叉
        if golden:
            bias = "buy"
        elif death:
            bias = "sell"
        elif was_ranging or bias == "flat":
            # 刚走出横盘 / 尚无方向：用当前均线位置接上，不回溯横盘假叉
            bias = "buy" if now_up else "sell"
        after[k] = bias
        was_ranging = False
    return map_prev_closed(candles_1m, tf_ms, after)


def map_prev_closed(candles_1m: list[list[str]], tf_ms: int, after: dict[int, str]) -> dict[int, str]:
    out: dict[int, str] = {}
    for c in candles_1m:
        ts = int(c[0])
        cur = ts // tf_ms * tf_ms
        out[ts] = after.get(cur - tf_ms, "flat")
    return out


def bias_ema_cross_window(
    candles_1m: list[list[str]],
    tf_min: int,
    *,
    fast: int = 8,
    slow: int = 21,
    window_bars: int = 8,
) -> dict[int, str]:
    """仅金叉/死叉后 window_bars 根 TF 内允许开仓；过期变 flat。"""
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    if len(closes) < slow + 2:
        return {int(c[0]): "flat" for c in candles_1m}
    ef, es = _ema(closes, fast), _ema(closes, slow)
    after: dict[int, str] = {}
    last_cross_i = -10_000
    last_side = "flat"
    for i, k in enumerate(keys):
        if i == 0:
            after[k] = "flat"
            continue
        prev_up, now_up = ef[i - 1] > es[i - 1], ef[i] > es[i]
        if not prev_up and now_up:
            last_cross_i, last_side = i, "buy"
        elif prev_up and not now_up:
            last_cross_i, last_side = i, "sell"
        if i - last_cross_i <= window_bars and last_side in ("buy", "sell"):
            after[k] = last_side
        else:
            after[k] = "flat"
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_ema_regime(candles_1m: list[list[str]], tf_min: int, fast: int = 8, slow: int = 21) -> dict[int, str]:
    """金叉后整段只多，死叉后整段只空（直到反向交叉）。"""
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    if len(closes) < slow + 2:
        return {int(c[0]): "flat" for c in candles_1m}
    ef, es = _ema(closes, fast), _ema(closes, slow)
    after: dict[int, str] = {}
    bias = "flat"
    for i, k in enumerate(keys):
        if i == 0:
            after[k] = "flat"
            continue
        prev_up, now_up = ef[i - 1] > es[i - 1], ef[i] > es[i]
        if not prev_up and now_up:
            bias = "buy"
        elif prev_up and not now_up:
            bias = "sell"
        after[k] = bias
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_ema_cross(candles_1m: list[list[str]], tf_min: int, fast: int = 8, slow: int = 21) -> dict[int, str]:
    return bias_ema_regime(candles_1m, tf_min, fast, slow)


def bias_macd(candles_1m: list[list[str]], tf_min: int) -> dict[int, str]:
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    if len(closes) < 40:
        return {int(c[0]): "flat" for c in candles_1m}
    dif, dea = _macd(closes)
    after: dict[int, str] = {}
    bias = "flat"
    for i, k in enumerate(keys):
        if i == 0:
            after[k] = "flat"
            continue
        prev_up = dif[i - 1] > dea[i - 1]
        now_up = dif[i] > dea[i]
        if not prev_up and now_up:
            bias = "buy"
        elif prev_up and not now_up:
            bias = "sell"
        elif now_up:
            bias = "buy"
        else:
            bias = "sell"
        after[k] = bias
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_rsi(candles_1m: list[list[str]], tf_min: int, n: int = 14) -> dict[int, str]:
    """RSI 趋势态：>55 偏多，<45 偏空（非极端反转）。"""
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    r = _rsi(closes, n)
    after: dict[int, str] = {}
    for i, k in enumerate(keys):
        if r[i] >= 55:
            after[k] = "buy"
        elif r[i] <= 45:
            after[k] = "sell"
        else:
            after[k] = "flat"
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_rsi_rev(candles_1m: list[list[str]], tf_min: int, n: int = 14) -> dict[int, str]:
    """RSI 反转：<30 抄底做多，>70 摸顶做空。"""
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    r = _rsi(closes, n)
    after: dict[int, str] = {}
    for i, k in enumerate(keys):
        if r[i] <= 30:
            after[k] = "buy"
        elif r[i] >= 70:
            after[k] = "sell"
        else:
            after[k] = "flat"
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_price_ema(candles_1m: list[list[str]], tf_min: int, n: int = 20) -> dict[int, str]:
    tf_ms = tf_min * 60 * 1000
    keys, closes = aggregate(candles_1m, tf_ms)
    e = _ema(closes, n)
    after: dict[int, str] = {}
    for i, k in enumerate(keys):
        if closes[i] > e[i]:
            after[k] = "buy"
        elif closes[i] < e[i]:
            after[k] = "sell"
        else:
            after[k] = "flat"
    return map_prev_closed(candles_1m, tf_ms, after)


def bias_dual_ema_align(candles_1m: list[list[str]]) -> dict[int, str]:
    """5m 与 15m EMA 同向才开。"""
    b5 = bias_ema_cross(candles_1m, 5)
    b15 = bias_ema_cross(candles_1m, 15)
    out = {}
    for c in candles_1m:
        ts = int(c[0])
        if b5.get(ts) == b15.get(ts) and b5.get(ts) in ("buy", "sell"):
            out[ts] = b5[ts]
        else:
            out[ts] = "flat"
    return out


def bias_none(candles_1m: list[list[str]]) -> dict[int, str]:
    """无高周期过滤：1m 自己两边都能开（用 m1 双边动量）。"""
    # mark all as both — handled by special trigger
    return {int(c[0]): "both" for c in candles_1m}


def m1_trigger_both(candles: list[list[str]], bias: str, *, _base=bt.m1_trigger) -> str:
    if len(candles) < 20:
        return "flat"
    closes = [float(c[4]) for c in candles]
    ef, es = _ema(closes, 5), _ema(closes, 13)
    c0, c1 = closes[-1], closes[-2]
    if bias == "both":
        if ef[-1] >= es[-1] and c0 >= c1:
            return "buy"
        if ef[-1] <= es[-1] and c0 <= c1:
            return "sell"
        return "flat"
    return _base(candles, bias)


def main() -> int:
    rows = json.loads(bt.CACHE.read_text(encoding="utf-8"))
    print("bars", len(rows))

    variants = [
        ("none_1m_ema", bias_none),
        ("ema_5m_8_21", lambda c: bias_ema_cross(c, 5)),
        ("ema_15m_8_21", lambda c: bias_ema_cross(c, 15)),
        ("ema_1h_8_21", lambda c: bias_ema_cross(c, 60)),
        ("ema_15m_12_26", lambda c: bias_ema_cross(c, 15, 12, 26)),
        ("macd_5m", lambda c: bias_macd(c, 5)),
        ("macd_15m", lambda c: bias_macd(c, 15)),
        ("rsi_trend_15m", lambda c: bias_rsi(c, 15)),
        ("rsi_rev_15m", lambda c: bias_rsi_rev(c, 15)),
        ("rsi_rev_5m", lambda c: bias_rsi_rev(c, 5)),
        ("price_ema20_5m", lambda c: bias_price_ema(c, 5, 20)),
        ("price_ema20_15m", lambda c: bias_price_ema(c, 15, 20)),
        ("ema_5m_and_15m", bias_dual_ema_align),
    ]

    orig_trigger = bt.m1_trigger
    bt.m1_trigger = m1_trigger_both  # type: ignore

    results = []
    for name, builder in variants:
        bias = builder(rows)
        w = bt.run_window(rows, h1_bias=bias)
        row = {
            "name": name,
            "n": w["n_trades"],
            "per_day": w["trades_per_day"],
            "win": w["win_rate"],
            "pnl": w["pnl"],
            "ret": w["ret_pct"],
            "dd": w["max_dd_pct"],
            "fees": w["fees"],
            "by_exit": {k: {"n": v["n"], "pnl": v["pnl"]} for k, v in w["by_exit"].items()},
        }
        results.append(row)
        print(
            f"{name:18s} n={row['n']:4d} /d={row['per_day']:5.1f} "
            f"win={row['win']:5.1f}% pnl={row['pnl']:7.1f}U dd={row['dd']:5.1f}%"
        )

    bt.m1_trigger = orig_trigger  # type: ignore
    results.sort(key=lambda x: x["pnl"], reverse=True)
    report = {
        "fixed": {"add": 10, "tp": 5, "sl": 20, "hold": 180, "note": "层止盈+满4均价止损"},
        "ranked_by_pnl": results,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== best by pnl ===")
    for r in results[:5]:
        print(f"  {r['name']}: pnl={r['pnl']}U win={r['win']}% /d={r['per_day']} dd={r['dd']}%")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
