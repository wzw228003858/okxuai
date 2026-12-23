#!/usr/bin/env python3
"""Re-test fee-positive scalp + exit breakdown."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import backtest_xau_scalp as bt  # noqa: E402
from okxuai.xau_scalp import detect_scalp, size_contracts, fee_floor_tp  # noqa: E402

CT = 0.001


def run_with_breakdown(candles, params):
    eq = float(params["seed_equity"])
    fee_rate = float(params["taker_fee"] if params.get("use_taker") else params["maker_fee"])
    cool = 0
    trades = []
    i = max(int(params["ema_slow"]) + 5, 40)
    peak = eq
    max_dd = 0.0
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
            trade_fee=float(params.get("trade_fee") or fee_rate),
            pullback_only=bool(params["pullback_only"]),
            min_strength=float(params["min_strength"]),
            slip_pad=float(params.get("slip_pad") or 1.2),
        )
        if sig.side == "flat":
            i += 1
            continue
        nxt = candles[i + 1]
        entry = float(nxt[1])
        sl_pts = abs(sig.entry - sig.sl)
        tp_pts = abs(sig.tp - sig.entry)
        if sig.side == "buy":
            tp, sl = entry + tp_pts, entry - sl_pts
        else:
            tp, sl = entry - tp_pts, entry + sl_pts
        sz = size_contracts(
            equity=eq,
            last=entry,
            sl_pts=sl_pts,
            risk_frac=float(params["risk_frac"]),
            lever=float(params["lever"]),
            ct_val=CT,
            min_sz=1.0,
            margin_cap_frac=float(params["margin_cap_frac"]),
        )
        fee_in = sz * CT * entry * fee_rate
        # 够费就走，但要带走一点净利：至少 floor*1.25 或 TP 的 45%
        floor = 2.0 * entry * fee_rate + float(params.get("slip_pad") or 1.2)
        fee_lock_pts = max(floor * 1.25, tp_pts * 0.45)
        if sig.atr > 0 and tp_pts > sig.atr * 1.8:
            i += 1
            continue
        if sig.atr > 0 and sig.atr < tp_pts * 0.35:
            i += 1
            continue
        exit_px, exit_why, held = entry, "time", 0
        max_hold = int(params["max_hold_bars"])
        j = i + 1
        while j < len(candles) and held < max_hold:
            bar = candles[j]
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            if sig.side == "buy":
                hit_tp, hit_sl = hi >= tp, lo <= sl
                if hit_tp:
                    exit_px, exit_why = tp, "tp"
                    break
                if hi >= entry + fee_lock_pts and not hit_sl:
                    exit_px, exit_why = entry + fee_lock_pts, "fee_lock"
                    break
                if hit_sl:
                    exit_px, exit_why = sl, "sl"
                    break
            else:
                hit_tp, hit_sl = lo <= tp, hi >= sl
                if hit_tp:
                    exit_px, exit_why = tp, "tp"
                    break
                if lo <= entry - fee_lock_pts and not hit_sl:
                    exit_px, exit_why = entry - fee_lock_pts, "fee_lock"
                    break
                if hit_sl:
                    exit_px, exit_why = sl, "sl"
                    break
            exit_px = cl
            j += 1
        fee = fee_in + sz * CT * exit_px * fee_rate
        raw = ((exit_px - entry) if sig.side == "buy" else (entry - exit_px)) * CT * sz
        pnl = raw - fee
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append({"exit_why": exit_why, "pnl": pnl, "raw": raw, "fee": fee, "tp_pts": tp_pts})
        cool = int(params["cooldown_bars"])
        i = j + 1

    by = {}
    for t in trades:
        k = t["exit_why"]
        by.setdefault(k, {"n": 0, "pnl": 0.0, "raw": 0.0, "fee": 0.0, "wins": 0})
        by[k]["n"] += 1
        by[k]["pnl"] += t["pnl"]
        by[k]["raw"] += t["raw"]
        by[k]["fee"] += t["fee"]
        if t["pnl"] > 0:
            by[k]["wins"] += 1
    for k, v in by.items():
        v["avg_pnl"] = round(v["pnl"] / v["n"], 4)
        v["pnl"] = round(v["pnl"], 2)
        v["raw"] = round(v["raw"], 2)
        v["fee"] = round(v["fee"], 2)
        v["win_rate"] = round(v["wins"] / v["n"] * 100, 1)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    n = len(trades)
    return {
        "n_trades": n,
        "win_rate": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - float(params["seed_equity"]), 2),
        "ret_pct": round((eq - float(params["seed_equity"])) / float(params["seed_equity"]) * 100, 2),
        "max_dd_pct": round(max_dd, 2),
        "fees": round(sum(t["fee"] for t in trades), 2),
        "by_exit": by,
        "fee_floor_example": fee_floor_tp(4340, fee_rate=fee_rate, slip_pad=float(params.get("slip_pad") or 1.2)),
        "avg_tp_pts": round(sum(t["tp_pts"] for t in trades) / n, 2) if n else 0,
    }


def main() -> int:
    raw = json.loads(bt.DATA.read_text(encoding="utf-8"))
    params = bt.load_params()
    params["min_strength"] = 0.85
    params["cooldown_bars"] = 25
    params["max_hold_bars"] = 10
    params["pullback_only"] = True
    params["risk_frac"] = 0.004
    report = {"params": params, "windows": {}}
    print(
        f"fee_floor@{4340}={fee_floor_tp(4340, fee_rate=0.0005, slip_pad=1.2)} "
        f"TP cfg={params['take_profit']} cool={params['cooldown_bars']}m hold={params['max_hold_bars']}m"
    )
    for name, n in [("3d", 3 * 1440), ("7d", 7 * 1440), ("14d", 14 * 1440), ("30d", 30 * 1440)]:
        w = run_with_breakdown(raw[-n:], params)
        report["windows"][name] = w
        print(
            f"{name}: trades={w['n_trades']} win={w['win_rate']}% "
            f"pnl={w['pnl']}U ret={w['ret_pct']}% dd={w['max_dd_pct']}% "
            f"fees={w['fees']} exits={ {k: v['n'] for k,v in w['by_exit'].items()} }"
        )
        for k, v in w["by_exit"].items():
            print(f"  {k}: n={v['n']} win={v['win_rate']}% pnl={v['pnl']} avg={v['avg_pnl']}")
    path = ROOT / "runs" / "backtest_xau_scalp.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
