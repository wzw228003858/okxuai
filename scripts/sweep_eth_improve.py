#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep profitability levers on ETH avg strategy (last 14d)."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_eth_avg_slot as bt  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402

OUT = ROOT / "runs" / "backtest_eth_improve_sweep.json"
CACHE = bt.CACHE


@dataclass
class Lot:
    entry: float
    sz: float


def avg_px(lots: list[Lot]) -> float:
    n = sum(l.entry * l.sz for l in lots)
    s = sum(l.sz for l in lots)
    return n / s if s else 0.0


def run_custom(
    candles: list[list[str]],
    bias: dict[int, str],
    *,
    add_pts: float,
    tp_pts: float,
    sl_pts: float,
    max_adds: int,
    max_hold: int,
    cool: int,
    fee: float,
    max_lots_cap: int | None = None,
    only_first_tp: bool = False,
    no_add: bool = False,
    trail_be_after: float | None = None,
    session_utc: tuple[int, int] | None = None,
    min_atr: float | None = None,
    equity0: float = 242.0,
    ct_val: float = 0.1,
) -> dict:
    """Flexible copy of slot engine for improvement experiments."""
    eq = equity0
    cool_left = 0
    trades = []
    i = 60
    peak = eq
    max_dd = 0.0
    max_open = max_lots_cap if max_lots_cap is not None else (1 + max_adds)

    while i < len(candles) - 2:
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        ts = int(candles[i][0])
        # session filter (UTC hour)
        if session_utc is not None:
            hour = (ts // 1000) % 86400 // 3600
            lo, hi = session_utc
            if not (lo <= hour < hi):
                i += 1
                continue

        b = bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        closes = [float(c[4]) for c in win]
        if len(closes) < 20 or b not in ("buy", "sell", "both"):
            i += 1
            continue
        # ATR gate
        if min_atr is not None:
            highs = [float(c[2]) for c in win]
            lows = [float(c[3]) for c in win]
            trs = []
            for k in range(1, min(15, len(win))):
                trs.append(
                    max(
                        highs[-k] - lows[-k],
                        abs(highs[-k] - closes[-k - 1]),
                        abs(lows[-k] - closes[-k - 1]),
                    )
                )
            atr = sum(trs) / max(len(trs), 1)
            if atr < min_atr:
                i += 1
                continue

        ef, es = _ema(closes, 5), _ema(closes, 13)
        c0, c1 = closes[-1], closes[-2]
        if b == "both":
            if ef[-1] >= es[-1] and c0 >= c1:
                side = "buy"
            elif ef[-1] <= es[-1] and c0 <= c1:
                side = "sell"
            else:
                i += 1
                continue
        elif b == "buy" and ef[-1] >= es[-1] and c0 >= c1:
            side = "buy"
        elif b == "sell" and ef[-1] <= es[-1] and c0 <= c1:
            side = "sell"
        else:
            i += 1
            continue

        entry = float(candles[i + 1][1])
        layer_sz = float(
            size_contracts(
                equity=eq,
                last=entry,
                sl_pts=add_pts * max_adds + sl_pts,
                risk_frac=0.008,
                lever=10.0,
                ct_val=ct_val,
                min_sz=1.0,
                margin_cap_frac=0.12,
            )
        )
        lots = [Lot(entry, layer_sz)]
        fees = layer_sz * ct_val * entry * fee
        realized = 0.0
        lot_tps = 0
        held = 0
        j = i + 1
        exit_why = "time"
        be_armed = False

        while j < len(candles) and lots:
            if max_hold and held >= max_hold:
                exit_why = "time"
                break
            bar = candles[j]
            op, hi, lo, cl = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            adverse_first = (side == "buy" and cl < op) or (side == "sell" and cl > op)

            def take_tps():
                nonlocal lots, fees, realized, lot_tps, exit_why, be_armed
                remain = []
                for lot in lots:
                    # optional: only first lot uses tight TP; adds use avg later — skip, use per-lot
                    tgt = trail_be_after
                    if side == "buy":
                        tp_px = lot.entry + tp_pts
                        hit = hi >= tp_px
                        if trail_be_after and hi >= lot.entry + trail_be_after:
                            be_armed = True
                        if be_armed and lo <= lot.entry:
                            # BE exit
                            fees += lot.sz * ct_val * lot.entry * fee
                            lot_tps += 1
                            continue
                    else:
                        tp_px = lot.entry - tp_pts
                        hit = lo <= tp_px
                        if trail_be_after and lo <= lot.entry - trail_be_after:
                            be_armed = True
                        if be_armed and hi >= lot.entry:
                            fees += lot.sz * ct_val * lot.entry * fee
                            lot_tps += 1
                            continue
                    if hit:
                        fees += lot.sz * ct_val * tp_px * fee
                        raw = ((tp_px - lot.entry) if side == "buy" else (lot.entry - tp_px)) * ct_val * lot.sz
                        realized += raw
                        lot_tps += 1
                    else:
                        remain.append(lot)
                lots = remain
                if not lots:
                    exit_why = "tp_all"
                    return True
                return False

            def do_adds():
                nonlocal lots, fees
                if no_add:
                    return
                while len(lots) < max_open:
                    if side == "buy":
                        need = min(l.entry for l in lots) - add_pts
                        if lo <= need:
                            lots.append(Lot(need, layer_sz))
                            fees += layer_sz * ct_val * need * fee
                        else:
                            break
                    else:
                        need = max(l.entry for l in lots) + add_pts
                        if hi >= need:
                            lots.append(Lot(need, layer_sz))
                            fees += layer_sz * ct_val * need * fee
                        else:
                            break

            def check_sl():
                nonlocal lots, fees, realized, exit_why
                if len(lots) < 1 + max_adds and not (no_add and len(lots) >= 1):
                    # original: SL only when full; if no_add, SL when 1 lot using sl_pts
                    if no_add:
                        pass
                    else:
                        return False
                if no_add:
                    a = avg_px(lots)
                    if side == "buy":
                        sl = a - sl_pts
                        if lo <= sl:
                            fees += sum(l.sz for l in lots) * ct_val * sl * fee
                            realized += sum((sl - l.entry) * ct_val * l.sz for l in lots)
                            lots = []
                            exit_why = "sl"
                            return True
                    else:
                        sl = a + sl_pts
                        if hi >= sl:
                            fees += sum(l.sz for l in lots) * ct_val * sl * fee
                            realized += sum((l.entry - sl) * ct_val * l.sz for l in lots)
                            lots = []
                            exit_why = "sl"
                            return True
                    return False
                if len(lots) < 1 + max_adds:
                    return False
                a = avg_px(lots)
                if side == "buy":
                    sl = a - sl_pts
                    if lo <= sl:
                        fees += sum(l.sz for l in lots) * ct_val * sl * fee
                        realized += sum((sl - l.entry) * ct_val * l.sz for l in lots)
                        lots = []
                        exit_why = "sl"
                        return True
                else:
                    sl = a + sl_pts
                    if hi >= sl:
                        fees += sum(l.sz for l in lots) * ct_val * sl * fee
                        realized += sum((l.entry - sl) * ct_val * l.sz for l in lots)
                        lots = []
                        exit_why = "sl"
                        return True
                return False

            if adverse_first:
                do_adds()
                if check_sl():
                    break
                if take_tps():
                    break
                if check_sl():
                    break
            else:
                if take_tps():
                    break
                if check_sl():
                    break
                do_adds()
                if check_sl():
                    break
            j += 1

        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(l.sz for l in lots) * ct_val * cl * fee
            realized += sum(
                ((cl - l.entry) if side == "buy" else (l.entry - cl)) * ct_val * l.sz for l in lots
            )
            if exit_why not in ("tp_all", "sl"):
                exit_why = "time" if held >= max_hold else "eof"

        pnl = realized - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append({"exit_why": exit_why, "pnl": pnl, "fee": fees})
        cool_left = cool
        i = max(j, i + 1) + 1

    wins = sum(1 for t in trades if t["pnl"] > 0)
    n = len(trades)
    days = max(len(candles) / 1440.0, 1e-9)
    by = {}
    for t in trades:
        by.setdefault(t["exit_why"], {"n": 0, "pnl": 0.0})
        by[t["exit_why"]]["n"] += 1
        by[t["exit_why"]]["pnl"] += t["pnl"]
    for v in by.values():
        v["pnl"] = round(v["pnl"], 2)
    return {
        "n": n,
        "per_day": round(n / days, 2),
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - equity0, 2),
        "dd": round(max_dd, 2),
        "fees": round(sum(t["fee"] for t in trades), 2),
        "by_exit": by,
    }


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))[-(14 * 1440) :]
    both = cmp.bias_none(rows)
    chop15 = cmp.bias_ema_regime_skip_chop(rows, 15, adx_min=25.0, mode="flat")
    print("bars", len(rows))

    experiments = [
        ("基线_无过滤_补10TP5SL20", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005)),
        ("基线_15m横盘过滤ADX25", chop15, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005)),
        ("抬TP到8", both, dict(add_pts=10, tp_pts=8, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005)),
        ("抬TP到10", both, dict(add_pts=10, tp_pts=10, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005)),
        ("最多补1次", both, dict(add_pts=10, tp_pts=5, sl_pts=15, max_adds=1, max_hold=180, cool=3, fee=0.0005)),
        ("禁止补仓_TP5SL8", both, dict(add_pts=10, tp_pts=5, sl_pts=8, max_adds=0, max_hold=60, cool=3, fee=0.0005, no_add=True)),
        ("禁止补仓_TP8SL10", both, dict(add_pts=10, tp_pts=8, sl_pts=10, max_adds=0, max_hold=90, cool=3, fee=0.0005, no_add=True)),
        ("maker费率万2", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0002)),
        ("ATR过滤_min3", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005, min_atr=3.0)),
        ("ATR过滤_min5", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005, min_atr=5.0)),
        ("欧美盘UTC13-22", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005, session_utc=(13, 22))),
        ("超时改90", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=90, cool=3, fee=0.0005)),
        ("浮盈3后保本", both, dict(add_pts=10, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005, trail_be_after=3.0)),
        ("横盘过滤+抬TP8", chop15, dict(add_pts=10, tp_pts=8, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0005)),
        ("横盘过滤+禁止补仓TP8SL10", chop15, dict(add_pts=10, tp_pts=8, sl_pts=10, max_adds=0, max_hold=90, cool=3, fee=0.0005, no_add=True)),
        ("横盘过滤+maker+TP8", chop15, dict(add_pts=10, tp_pts=8, sl_pts=20, max_adds=3, max_hold=180, cool=3, fee=0.0002)),
    ]

    results = []
    for name, bias, kw in experiments:
        w = run_custom(rows, bias, **kw)
        results.append({"name": name, **w})
        print(
            f"{name:28s} n={w['n']:4d} /d={w['per_day']:5.1f} "
            f"win={w['win']:5.1f}% pnl={w['pnl']:7.1f}U dd={w['dd']:5.1f}% fee={w['fees']:.1f}"
        )

    results.sort(key=lambda x: x["pnl"], reverse=True)
    OUT.write_text(json.dumps({"ranked": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== TOP ===")
    for r in results[:6]:
        print(f"  {r['name']}: {r['pnl']}U win={r['win']}% /d={r['per_day']} dd={r['dd']}%")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
