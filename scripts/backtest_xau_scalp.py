#!/usr/bin/env python3
"""Backtest XAU directional scalp on local 1m candles (fee-aware, no live)."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.xau_scalp import detect_scalp, size_contracts  # noqa: E402

DATA = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_scalp.json"
REC = ROOT / "runs" / "recommend_xau_scalp.json"

CT_VAL = 0.001
MIN_SZ = 1.0


@dataclass
class Trade:
    side: str
    entry: float
    exit: float
    sz: int
    pnl: float
    fee: float
    reason: str
    exit_why: str
    bars_held: int
    ts_entry: int
    ts_exit: int


def load_params() -> dict:
    p = {
        "ema_fast": 8,
        "ema_slow": 21,
        "pullback_atr_frac": 0.28,
        "take_profit": 5.5,
        "sl_atr_mult": 0.65,
        "maker_fee": 0.0002,
        "trade_fee": 0.0005,
        "taker_fee": 0.0005,
        "slip_pad": 1.2,
        "risk_frac": 0.006,
        "margin_cap_frac": 0.18,
        "lever": 10.0,
        "cooldown_bars": 15,
        "max_hold_bars": 8,
        "pullback_only": True,
        "min_strength": 0.70,
        "seed_equity": 242.0,
        "use_taker": True,
    }
    if REC.exists():
        try:
            raw = json.loads(REC.read_text(encoding="utf-8")).get("params") or {}
            for k in list(p.keys()):
                if k in raw:
                    p[k] = raw[k]
            if "cooldown_sec" in raw:
                p["cooldown_bars"] = max(1, int(float(raw["cooldown_sec"]) // 60))
            if "max_hold_sec" in raw:
                p["max_hold_bars"] = max(1, int(float(raw["max_hold_sec"]) // 60))
            if "trade_fee" in raw:
                p["taker_fee"] = float(raw["trade_fee"])
                p["trade_fee"] = float(raw["trade_fee"])
        except Exception:
            pass
    return p


def run_window(candles: list[list[str]], params: dict) -> dict:
    eq = float(params["seed_equity"])
    fee_rate = float(params["taker_fee"] if params.get("use_taker") else params["maker_fee"])
    cool = 0
    trades: list[Trade] = []
    i = max(int(params["ema_slow"]) + 5, 40)
    peak = eq
    max_dd = 0.0
    wins = 0

    while i < len(candles) - 2:
        if cool > 0:
            cool -= 1
            i += 1
            continue

        win = candles[max(0, i - 200) : i + 1]
        sig = detect_scalp(
            win,
            ema_fast_n=int(params["ema_fast"]),
            ema_slow_n=int(params["ema_slow"]),
            pullback_atr_frac=float(params["pullback_atr_frac"]),
            take_profit=float(params["take_profit"]),
            sl_atr_mult=float(params["sl_atr_mult"]),
            maker_fee=float(params["maker_fee"]),
            trade_fee=float(params.get("trade_fee") or params.get("taker_fee") or 0.0005),
            pullback_only=bool(params["pullback_only"]),
            min_strength=float(params["min_strength"]),
            slip_pad=float(params.get("slip_pad") or 1.2),
        )
        if sig.side == "flat":
            i += 1
            continue

        # enter next bar open (no look-ahead on signal bar close)
        nxt = candles[i + 1]
        entry = float(nxt[1])  # open
        sl_pts = abs(sig.entry - sig.sl)
        # rebuild tp/sl from actual entry
        tp_pts = abs(sig.tp - sig.entry)
        if sig.side == "buy":
            tp = entry + tp_pts
            sl = entry - sl_pts
        else:
            tp = entry - tp_pts
            sl = entry + sl_pts

        sz = size_contracts(
            equity=eq,
            last=entry,
            sl_pts=sl_pts,
            risk_frac=float(params["risk_frac"]),
            lever=float(params["lever"]),
            ct_val=CT_VAL,
            min_sz=MIN_SZ,
            margin_cap_frac=float(params["margin_cap_frac"]),
        )
        fee_in = sz * CT_VAL * entry * fee_rate

        exit_px = entry
        exit_why = "time"
        held = 0
        max_hold = int(params["max_hold_bars"])
        j = i + 1
        while j < len(candles) and held < max_hold:
            bar = candles[j]
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            if sig.side == "buy":
                # adverse first (conservative)
                if lo <= sl:
                    exit_px, exit_why = sl, "sl"
                    break
                if hi >= tp:
                    exit_px, exit_why = tp, "tp"
                    break
            else:
                if hi >= sl:
                    exit_px, exit_why = sl, "sl"
                    break
                if lo <= tp:
                    exit_px, exit_why = tp, "tp"
                    break
            exit_px = cl
            j += 1

        fee_out = sz * CT_VAL * exit_px * fee_rate
        fee = fee_in + fee_out
        if sig.side == "buy":
            raw = (exit_px - entry) * CT_VAL * sz
        else:
            raw = (entry - exit_px) * CT_VAL * sz
        pnl = raw - fee
        eq += pnl
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        max_dd = max(max_dd, dd)
        if pnl > 0:
            wins += 1

        trades.append(
            Trade(
                side=sig.side,
                entry=entry,
                exit=exit_px,
                sz=sz,
                pnl=round(pnl, 4),
                fee=round(fee, 4),
                reason=sig.reason,
                exit_why=exit_why,
                bars_held=held,
                ts_entry=int(nxt[0]),
                ts_exit=int(candles[min(j, len(candles) - 1)][0]),
            )
        )
        cool = int(params["cooldown_bars"])
        i = j + 1

    n = len(trades)
    gross = sum(t.pnl for t in trades)
    fees = sum(t.fee for t in trades)
    tp_n = sum(1 for t in trades if t.exit_why == "tp")
    sl_n = sum(1 for t in trades if t.exit_why == "sl")
    time_n = sum(1 for t in trades if t.exit_why == "time")
    return {
        "n_bars": len(candles),
        "n_trades": n,
        "wins": wins,
        "win_rate": round(wins / n * 100, 2) if n else 0.0,
        "equity0": float(params["seed_equity"]),
        "equity1": round(eq, 2),
        "pnl": round(gross, 2),
        "ret_pct": round((eq - float(params["seed_equity"])) / float(params["seed_equity"]) * 100, 2),
        "fees": round(fees, 2),
        "max_dd_pct": round(max_dd, 2),
        "exits": {"tp": tp_n, "sl": sl_n, "time": time_n},
        "avg_pnl": round(gross / n, 4) if n else 0.0,
        "trades_sample": [t.__dict__ for t in trades[:8] + trades[-4:]],
    }


def main() -> int:
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    params = load_params()
    # windows in 1m bars
    windows = {
        "3d": 3 * 24 * 60,
        "7d": 7 * 24 * 60,
        "14d": 14 * 24 * 60,
        "30d": 30 * 24 * 60,
    }
    report: dict = {"params": params, "data_bars": len(raw), "windows": {}}
    for name, n in windows.items():
        if len(raw) < n + 100:
            continue
        chunk = raw[-(n):]
        report["windows"][name] = run_window(chunk, params)
        w = report["windows"][name]
        print(
            f"{name}: trades={w['n_trades']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U ret={w['ret_pct']}% dd={w['max_dd_pct']}% "
            f"exits={w['exits']} fees={w['fees']}"
        )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
