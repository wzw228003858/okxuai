#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETH equal-size add with mixed TP/SL anchors.

Rules (user):
- 止盈：按「每次开单」自己的开仓价 ± TP（分层止盈）
- 止损：仅当持仓满 4 份（1开+3补）时，按综合均价 ± SL 触发；未满仓不止损
- 补仓：等额，逆势每 ADD 点补一次；同时最多 MAX_ADDS 次补仓位
- 某层止盈腾出名额后，空位可再补（满仓条件解除则暂停止损，直到再次补满）
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.paths import app_root  # noqa: E402
from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402

INST = "ETH-USDT-SWAP"
ADD_PTS = 10.0
TP_PTS = 5.0
SL_PTS = 20.0
MAX_ADDS = 3  # concurrent add slots (max open lots = 1 + MAX_ADDS)
COOL_BARS = 3  # 短冷却
# 方向周期：15m EMA 金叉/死叉（也可用 1H，改 TF_MS）
TF_MS = 15 * 60 * 1000
TF_LABEL = "15m"
H1_EMA_FAST = 8
H1_EMA_SLOW = 21
CT_VAL = 0.1
FEE = 0.0005
OUT = ROOT / "runs" / "backtest_eth_avg_slot.json"
CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"


@dataclass
class Lot:
    entry: float
    sz: float


def client() -> OkxClient:
    load_dotenv(app_root() / ".env", override=True)
    return OkxClient(
        os.getenv("OKX_API_KEY") or os.getenv("OKX_LIVE_API_KEY") or "x",
        os.getenv("OKX_API_SECRET") or os.getenv("OKX_LIVE_API_SECRET") or "y",
        os.getenv("OKX_API_PASSPHRASE") or os.getenv("OKX_LIVE_API_PASSPHRASE") or "z",
    )


def load_rows(c: OkxClient) -> list[list[str]]:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    try:
        tip = (
            c.request(
                "GET",
                "/api/v5/market/candles",
                params={"instId": INST, "bar": "1m", "limit": "100"},
            ).get("data")
            or []
        )
        m = {int(r[0]): r for r in rows}
        for r in tip:
            m[int(r[0])] = r
        rows = [m[k] for k in sorted(m)]
        CACHE.write_text(json.dumps(rows), encoding="utf-8")
    except Exception as e:
        print("tip skip", e)
    print("bars", len(rows))
    return rows


def avg_px(lots: list[Lot]) -> float:
    notional = sum(l.entry * l.sz for l in lots)
    sz = sum(l.sz for l in lots)
    return notional / sz if sz else 0.0


def build_tf_bias(candles_1m: list[list[str]]) -> dict[int, str]:
    """1m ts -> 方向。用「已收盘」TF(默认15m) 的 EMA金叉/死叉状态，避免未来函数。"""
    buckets: dict[int, list] = {}
    for c in candles_1m:
        ts = int(c[0])
        h = ts // TF_MS * TF_MS
        o, hgh, low, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
        if h not in buckets:
            buckets[h] = [o, hgh, low, cl]
        else:
            b = buckets[h]
            b[1] = max(b[1], hgh)
            b[2] = min(b[2], low)
            b[3] = cl
    hours = sorted(buckets)
    closes = [buckets[h][3] for h in hours]
    if len(closes) < H1_EMA_SLOW + 2:
        return {int(c[0]): "flat" for c in candles_1m}

    ef = _ema(closes, H1_EMA_FAST)
    es = _ema(closes, H1_EMA_SLOW)
    bias_after: dict[int, str] = {}
    bias = "flat"
    for i, h in enumerate(hours):
        if i == 0:
            bias_after[h] = "flat"
            continue
        prev_up = ef[i - 1] > es[i - 1]
        now_up = ef[i] > es[i]
        if not prev_up and now_up:
            bias = "buy"  # 金叉
        elif prev_up and not now_up:
            bias = "sell"  # 死叉
        elif now_up:
            bias = "buy"
        else:
            bias = "sell"
        bias_after[h] = bias

    # 1m 使用「上一根已收盘 TF」的方向
    out: dict[int, str] = {}
    for c in candles_1m:
        ts = int(c[0])
        cur = ts // TF_MS * TF_MS
        prev = cur - TF_MS
        out[ts] = bias_after.get(prev, "flat")
    return out


# 兼容旧名
build_h1_bias = build_tf_bias


def m1_trigger(candles: list[list[str]], bias: str) -> str:
    """高周期定方向后，1m 顺势触发开单（EMA5/13 + 动量）。"""
    if bias not in ("buy", "sell") or len(candles) < 20:
        return "flat"
    closes = [float(c[4]) for c in candles]
    ef = _ema(closes, 5)
    es = _ema(closes, 13)
    c0, c1 = closes[-1], closes[-2]
    if bias == "buy" and ef[-1] >= es[-1] and c0 >= c1:
        return "buy"
    if bias == "sell" and ef[-1] <= es[-1] and c0 <= c1:
        return "sell"
    return "flat"


def run_window(
    candles: list[list[str]],
    *,
    equity0: float = 242.0,
    h1_bias: dict[int, str] | None = None,
) -> dict:
    eq = equity0
    cool = 0
    trades: list[dict] = []
    i = 60
    peak = eq
    max_dd = 0.0
    if h1_bias is None:
        h1_bias = build_h1_bias(candles)

    while i < len(candles) - 2:
        if cool > 0:
            cool -= 1
            i += 1
            continue

        ts = int(candles[i][0])
        bias = h1_bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        side = m1_trigger(win, bias)
        if side == "flat":
            i += 1
            continue

        # 下一根开盘进场
        nxt = candles[i + 1]
        entry = float(nxt[1])

        layer_sz = float(
            size_contracts(
                equity=eq,
                last=entry,
                sl_pts=ADD_PTS * MAX_ADDS + SL_PTS,
                risk_frac=0.008,
                lever=10.0,
                ct_val=CT_VAL,
                min_sz=1.0,
                margin_cap_frac=0.12,
            )
        )
        lots = [Lot(entry, layer_sz)]
        fees = layer_sz * CT_VAL * entry * FEE
        realized = 0.0
        lot_tps = 0
        adds_done = 0
        max_lots = 1
        held = 0
        max_hold = 180  # 超时强平（分钟/根）
        j = i + 1
        exit_why = "time"

        def take_lot_tps(hi: float, lo: float) -> str | None:
            nonlocal lots, fees, realized, lot_tps, exit_why
            remain: list[Lot] = []
            for lot in lots:
                if side == "buy":
                    hit_tp = hi >= lot.entry + TP_PTS
                    tp_px = lot.entry + TP_PTS
                else:
                    hit_tp = lo <= lot.entry - TP_PTS
                    tp_px = lot.entry - TP_PTS
                if hit_tp:
                    fees += lot.sz * CT_VAL * tp_px * FEE
                    raw = (
                        (tp_px - lot.entry) if side == "buy" else (lot.entry - tp_px)
                    ) * CT_VAL * lot.sz
                    realized += raw
                    lot_tps += 1
                else:
                    remain.append(lot)
            lots = remain
            if not lots:
                exit_why = "tp_all"
                return "tp_all"
            return None

        def do_adds(hi: float, lo: float) -> None:
            nonlocal lots, fees, adds_done, max_lots
            while len(lots) < 1 + MAX_ADDS:
                if side == "buy":
                    need = min(l.entry for l in lots) - ADD_PTS
                    if lo <= need:
                        lots.append(Lot(need, layer_sz))
                        fees += layer_sz * CT_VAL * need * FEE
                        adds_done += 1
                        max_lots = max(max_lots, len(lots))
                    else:
                        break
                else:
                    need = max(l.entry for l in lots) + ADD_PTS
                    if hi >= need:
                        lots.append(Lot(need, layer_sz))
                        fees += layer_sz * CT_VAL * need * FEE
                        adds_done += 1
                        max_lots = max(max_lots, len(lots))
                    else:
                        break

        def check_avg_sl(hi: float, lo: float) -> str | None:
            """止损仅在持仓满 4 份时，按综合均价触发。"""
            nonlocal lots, fees, realized, exit_why
            if len(lots) < 1 + MAX_ADDS:
                return None
            a = avg_px(lots)
            if side == "buy":
                sl = a - SL_PTS
                if lo <= sl:
                    fees += sum(l.sz for l in lots) * CT_VAL * sl * FEE
                    raw = sum((sl - l.entry) * CT_VAL * l.sz for l in lots)
                    realized += raw
                    lots = []
                    exit_why = "sl"
                    return "sl"
            else:
                sl = a + SL_PTS
                if hi >= sl:
                    fees += sum(l.sz for l in lots) * CT_VAL * sl * FEE
                    raw = sum((l.entry - sl) * CT_VAL * l.sz for l in lots)
                    realized += raw
                    lots = []
                    exit_why = "sl"
                    return "sl"
            return None

        while j < len(candles) and lots:
            if max_hold and held >= max_hold:
                exit_why = "time"
                break
            bar = candles[j]
            op, hi, lo, cl = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            # 逆势K优先补仓/止损；顺势K优先分层止盈（避免同根乱序）
            adverse_first = (side == "buy" and cl < op) or (side == "sell" and cl > op)
            if adverse_first:
                do_adds(hi, lo)
                if check_avg_sl(hi, lo):
                    break
                if take_lot_tps(hi, lo):
                    break
                if check_avg_sl(hi, lo):  # 某层止盈后均价变了，止损重挂再判一次
                    break
            else:
                if take_lot_tps(hi, lo):
                    break
                if check_avg_sl(hi, lo):
                    break
                do_adds(hi, lo)
                if check_avg_sl(hi, lo):  # 补仓后均价变了，止损重挂
                    break

            j += 1

        # 超时或样本末尾仍持仓 → 收盘强平
        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(l.sz for l in lots) * CT_VAL * cl * FEE
            raw = sum(
                ((cl - l.entry) if side == "buy" else (l.entry - cl)) * CT_VAL * l.sz
                for l in lots
            )
            realized += raw
            if exit_why not in ("tp_all", "sl", "time"):
                exit_why = "eof"

        pnl = realized - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append(
            {
                "exit_why": exit_why,
                "pnl": pnl,
                "fee": fees,
                "side": side,
                "lot_tps": lot_tps,
                "adds": adds_done,
                "max_lots": max_lots,
                "held": held,
            }
        )
        cool = COOL_BARS
        i = max(j, i + 1) + 1

    by: dict = {}
    for t in trades:
        k = t["exit_why"]
        by.setdefault(k, {"n": 0, "pnl": 0.0, "wins": 0})
        by[k]["n"] += 1
        by[k]["pnl"] += t["pnl"]
        if t["pnl"] > 0:
            by[k]["wins"] += 1
    for k, v in by.items():
        v["pnl"] = round(v["pnl"], 2)
        v["win_rate"] = round(v["wins"] / v["n"] * 100, 1) if v["n"] else 0
        v["avg"] = round(v["pnl"] / v["n"], 4) if v["n"] else 0

    wins = sum(1 for t in trades if t["pnl"] > 0)
    n = len(trades)
    days = max(len(candles) / 1440.0, 1e-9)
    return {
        "n_bars": len(candles),
        "n_days": round(days, 2),
        "n_trades": n,
        "trades_per_day": round(n / days, 2),
        "win_rate": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - equity0, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "max_dd_pct": round(max_dd, 2),
        "fees": round(sum(t["fee"] for t in trades), 2),
        "equity1": round(eq, 2),
        "avg_adds": round(sum(t["adds"] for t in trades) / n, 2) if n else 0,
        "avg_lot_tps": round(sum(t["lot_tps"] for t in trades) / n, 2) if n else 0,
        "avg_max_lots": round(sum(t["max_lots"] for t in trades) / n, 2) if n else 0,
        "by_exit": by,
        "sample": trades[:8],
    }


def main() -> int:
    global CT_VAL
    c = client()
    try:
        CT_VAL = float(c.get_instrument(INST).get("ctVal") or 0.1)
    except Exception as e:
        print("inst", e)
    rows = load_rows(c)
    h1_bias = build_tf_bias(rows)
    n_buy = sum(1 for v in h1_bias.values() if v == "buy")
    n_sell = sum(1 for v in h1_bias.values() if v == "sell")
    print(f"{TF_LABEL}_bias bars buy={n_buy} sell={n_sell} flat={len(h1_bias)-n_buy-n_sell}")
    variants = [
        ("slot_add10_tp5_sl20", 10.0, 5.0, 20.0),
        ("slot_add10_tp5_sl25", 10.0, 5.0, 25.0),
        ("slot_add10_tp5_sl10", 10.0, 5.0, 10.0),
        ("slot_add5_tp5_sl20", 5.0, 5.0, 20.0),
    ]
    report: dict = {
        "inst": INST,
        "rules": {
            "entry": f"{TF_LABEL} EMA{H1_EMA_FAST}/{H1_EMA_SLOW} 金叉偏多、死叉偏空；1m EMA5/13顺势触发",
            "tp": "每笔开仓价单独止盈（entry±TP）",
            "sl": f"仅持仓满{1 + MAX_ADDS}份时按综合均价止损（avg±SL）；未满仓不止损",
            "hold": "最长180根1m超时强平；否则层止盈或满仓均价止损",
            "add": f"等额逆势每ADD补一次，同时最多{MAX_ADDS}次补仓；层止盈腾空位可再补",
            "max_concurrent_adds": MAX_ADDS,
            "sl_only_when_full": True,
        },
        "ctVal": CT_VAL,
        "variants": {},
    }
    global ADD_PTS, TP_PTS, SL_PTS
    for name, add, tp, sl in variants:
        ADD_PTS, TP_PTS, SL_PTS = add, tp, sl
        w = run_window(rows, h1_bias=h1_bias)
        report["variants"][name] = {
            "add": add,
            "tp": tp,
            "sl": sl,
            **{k: w[k] for k in w if k != "sample"},
            "sample": w["sample"],
        }
        exits = {k: v["n"] for k, v in w["by_exit"].items()}
        print(
            f"{name}: n={w['n_trades']} /day={w['trades_per_day']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U dd={w['max_dd_pct']}% adds={w['avg_adds']} lot_tps={w['avg_lot_tps']} "
            f"max_lots={w['avg_max_lots']} exits={exits}"
        )
        for k, v in w["by_exit"].items():
            print(f"  {k}: n={v['n']} win={v['win_rate']}% pnl={v['pnl']} avg={v['avg']}")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
