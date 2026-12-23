#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETH equal-size add (max 3) + avg TP5 / SL10, add every 10 pts."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.paths import app_root  # noqa: E402
from okxuai.xau_scalp import detect_scalp, size_contracts  # noqa: E402

INST = "ETH-USDT-SWAP"
ADD_PTS = 10.0
TP_PTS = 5.0
SL_PTS = 10.0
MAX_ADDS = 3  # total layers = 1 + MAX_ADDS
CT_VAL = 0.1
FEE = 0.0005
OUT = ROOT / "runs" / "backtest_eth_avg.json"
CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"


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


def avg_px(fills: list[tuple[float, float]]) -> float:
    notional = sum(p * s for p, s in fills)
    sz = sum(s for _, s in fills)
    return notional / sz if sz else 0.0


def run_window(candles: list[list[str]], *, equity0: float = 242.0) -> dict:
    eq = equity0
    cool = 0
    trades: list[dict] = []
    i = 60
    peak = eq
    max_dd = 0.0

    while i < len(candles) - 2:
        if cool > 0:
            cool -= 1
            i += 1
            continue

        win = candles[max(0, i - 240) : i + 1]
        sig = detect_scalp(
            win,
            take_profit=TP_PTS,
            trade_fee=FEE,
            slip_pad=0.0,
            min_strength=0.62,
            strict_entry=True,
            tick=0.01,
            atr_tp_lo=0.35,
            atr_tp_hi=2.0,
            min_body_atr=0.20,
            pullback_atr_frac=0.35,
        )
        if sig.side == "flat":
            i += 1
            continue
        if sig.reason.endswith("pb_break") and sig.strength < 0.70:
            i += 1
            continue

        lows = [float(c[3]) for c in win]
        highs = [float(c[2]) for c in win]
        c0 = float(win[-1][4])
        atr = max(sig.atr, 0.5)
        if sig.side == "buy" and (c0 - lows[-2]) > atr * 3.0:
            i += 1
            continue
        if sig.side == "sell" and (highs[-2] - c0) > atr * 3.0:
            i += 1
            continue

        nxt = candles[i + 1]
        sig_px = float(candles[i][4])
        if sig.side == "buy":
            if float(nxt[2]) < sig_px:
                i += 1
                continue
            entry = max(float(nxt[1]), sig_px)
        else:
            if float(nxt[3]) > sig_px:
                i += 1
                continue
            entry = min(float(nxt[1]), sig_px)

        # size one layer; worst adverse ≈ 3*ADD + SL from first ≈ 40 pts on full pyramid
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
        fills: list[tuple[float, float]] = [(entry, layer_sz)]
        fees = layer_sz * CT_VAL * entry * FEE
        side = sig.side
        exit_px, exit_why, held = entry, "time", 0
        max_hold = 180
        j = i + 1
        last_fill = entry

        while j < len(candles) and held < max_hold:
            bar = candles[j]
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            a = avg_px(fills)
            n_adds = len(fills) - 1

            # adds first (same bar order: adverse touch add before TP if both; SL after adds)
            if side == "buy":
                # add when price drops ADD_PTS from last fill
                while n_adds < MAX_ADDS and lo <= last_fill - ADD_PTS:
                    add_px = last_fill - ADD_PTS
                    fills.append((add_px, layer_sz))
                    fees += layer_sz * CT_VAL * add_px * FEE
                    last_fill = add_px
                    n_adds += 1
                    a = avg_px(fills)
                tp, sl = a + TP_PTS, a - SL_PTS
                if hi >= tp:
                    exit_px, exit_why = tp, "tp"
                    break
                if lo <= sl:
                    exit_px, exit_why = sl, "sl"
                    break
            else:
                while n_adds < MAX_ADDS and hi >= last_fill + ADD_PTS:
                    add_px = last_fill + ADD_PTS
                    fills.append((add_px, layer_sz))
                    fees += layer_sz * CT_VAL * add_px * FEE
                    last_fill = add_px
                    n_adds += 1
                    a = avg_px(fills)
                tp, sl = a - TP_PTS, a + SL_PTS
                if lo <= tp:
                    exit_px, exit_why = tp, "tp"
                    break
                if hi >= sl:
                    exit_px, exit_why = sl, "sl"
                    break
            exit_px = cl
            j += 1

        total_sz = sum(s for _, s in fills)
        a = avg_px(fills)
        fees += total_sz * CT_VAL * exit_px * FEE
        raw = ((exit_px - a) if side == "buy" else (a - exit_px)) * CT_VAL * total_sz
        pnl = raw - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append(
            {
                "exit_why": exit_why,
                "pnl": pnl,
                "fee": fees,
                "side": side,
                "layers": len(fills),
                "avg": round(a, 4),
                "exit": round(exit_px, 4),
                "sz": round(total_sz, 2),
                "held": held,
            }
        )
        cool = 12
        i = j + 1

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

    by_layers: dict = {}
    for t in trades:
        k = str(t["layers"])
        by_layers.setdefault(k, {"n": 0, "pnl": 0.0, "wins": 0})
        by_layers[k]["n"] += 1
        by_layers[k]["pnl"] += t["pnl"]
        if t["pnl"] > 0:
            by_layers[k]["wins"] += 1
    for k, v in by_layers.items():
        v["pnl"] = round(v["pnl"], 2)
        v["win_rate"] = round(v["wins"] / v["n"] * 100, 1) if v["n"] else 0

    wins = sum(1 for t in trades if t["pnl"] > 0)
    n = len(trades)
    return {
        "n_bars": len(candles),
        "n_trades": n,
        "win_rate": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - equity0, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "max_dd_pct": round(max_dd, 2),
        "fees": round(sum(t["fee"] for t in trades), 2),
        "equity1": round(eq, 2),
        "avg_layers": round(sum(t["layers"] for t in trades) / n, 2) if n else 0,
        "by_exit": by,
        "by_layers": by_layers,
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
    report = {
        "inst": INST,
        "rules": {
            "add_pts": ADD_PTS,
            "tp_pts": TP_PTS,
            "sl_pts": SL_PTS,
            "max_adds": MAX_ADDS,
            "note": "等额补仓最多3次；TP/SL相对当前均价；补仓间距10点",
        },
        "ctVal": CT_VAL,
        "windows": {},
    }
    for name, n in [("all", len(rows)), ("3d", 3 * 1440), ("7d", 7 * 1440), ("14d", 14 * 1440)]:
        w = run_window(rows[-n:] if n < len(rows) else rows)
        report["windows"][name] = w
        print(
            f"{name}: trades={w['n_trades']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U ret={w['ret_pct']}% dd={w['max_dd_pct']}% "
            f"avg_layers={w['avg_layers']} exits={ {k: v['n'] for k, v in w['by_exit'].items()} }"
        )
        print(f"  layers={w['by_layers']}")
        for k, v in w["by_exit"].items():
            print(f"  {k}: n={v['n']} win={v['win_rate']}% pnl={v['pnl']} avg={v['avg']}")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
