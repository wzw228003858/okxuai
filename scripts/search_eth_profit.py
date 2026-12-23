#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deep search: >=20 trades/day AND pnl>0 on ETH avg/scalp variants."""
from __future__ import annotations

import itertools
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_profit_search.json"
CT = 0.1


@dataclass
class Lot:
    entry: float
    sz: float


def avg_px(lots: list[Lot]) -> float:
    n = sum(l.entry * l.sz for l in lots)
    s = sum(l.sz for l in lots)
    return n / s if s else 0.0


def atr_last(win: list[list[str]], n: int = 14) -> float:
    if len(win) < 3:
        return 0.0
    closes = [float(c[4]) for c in win]
    highs = [float(c[2]) for c in win]
    lows = [float(c[3]) for c in win]
    trs = []
    for k in range(1, min(n + 1, len(win))):
        trs.append(
            max(
                highs[-k] - lows[-k],
                abs(highs[-k] - closes[-k - 1]),
                abs(lows[-k] - closes[-k - 1]),
            )
        )
    return sum(trs) / max(len(trs), 1)


def run(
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
    no_add: bool = False,
    sl_always: bool = False,
    min_atr: float = 0.0,
    max_atr: float = 9999.0,
    m1_mode: str = "ema",  # ema | mom | either
    equity0: float = 242.0,
) -> dict:
    eq = equity0
    cool_left = 0
    trades = []
    i = 40
    peak = eq
    max_dd = 0.0
    max_open = 1 if no_add else (1 + max_adds)

    while i < len(candles) - 2:
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        ts = int(candles[i][0])
        b = bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        closes = [float(c[4]) for c in win]
        if len(closes) < 15:
            i += 1
            continue
        atr = atr_last(win)
        if atr < min_atr or atr > max_atr:
            i += 1
            continue

        ef, es = _ema(closes, 5), _ema(closes, 13)
        c0, c1, c2 = closes[-1], closes[-2], closes[-3]
        o0 = float(win[-1][1])

        def want(side: str) -> bool:
            if m1_mode == "ema":
                if side == "buy":
                    return ef[-1] >= es[-1] and c0 >= c1
                return ef[-1] <= es[-1] and c0 <= c1
            if m1_mode == "mom":
                if side == "buy":
                    return c0 > c1 > c2 or (c0 > o0 and c0 > c1)
                return c0 < c1 < c2 or (c0 < o0 and c0 < c1)
            # either
            if side == "buy":
                return (ef[-1] >= es[-1] and c0 >= c1) or (c0 > c1 > c2)
            return (ef[-1] <= es[-1] and c0 <= c1) or (c0 < c1 < c2)

        side = None
        if b == "both":
            if want("buy") and not want("sell"):
                side = "buy"
            elif want("sell") and not want("buy"):
                side = "sell"
        elif b == "buy" and want("buy"):
            side = "buy"
        elif b == "sell" and want("sell"):
            side = "sell"
        if side is None:
            i += 1
            continue

        entry = float(candles[i + 1][1])
        layer_sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=entry,
                sl_pts=max(sl_pts, add_pts * max_adds + sl_pts * 0.5),
                risk_frac=0.006,
                lever=10.0,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=0.10,
            )
        )
        lots = [Lot(entry, layer_sz)]
        fees = layer_sz * CT * entry * fee
        realized = 0.0
        held = 0
        j = i + 1
        exit_why = "time"

        while j < len(candles) and lots:
            if max_hold and held >= max_hold:
                exit_why = "time"
                break
            bar = candles[j]
            op, hi, lo, cl = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            adverse = (side == "buy" and cl < op) or (side == "sell" and cl > op)

            def tps() -> bool:
                nonlocal lots, fees, realized, exit_why
                remain = []
                for lot in lots:
                    if side == "buy":
                        tp_px = lot.entry + tp_pts
                        hit = hi >= tp_px
                    else:
                        tp_px = lot.entry - tp_pts
                        hit = lo <= tp_px
                    if hit:
                        fees += lot.sz * CT * tp_px * fee
                        realized += ((tp_px - lot.entry) if side == "buy" else (lot.entry - tp_px)) * CT * lot.sz
                    else:
                        remain.append(lot)
                lots = remain
                if not lots:
                    exit_why = "tp_all"
                    return True
                return False

            def adds() -> None:
                nonlocal lots, fees
                if no_add:
                    return
                while len(lots) < max_open:
                    if side == "buy":
                        need = min(x.entry for x in lots) - add_pts
                        if lo <= need:
                            lots.append(Lot(need, layer_sz))
                            fees += layer_sz * CT * need * fee
                        else:
                            break
                    else:
                        need = max(x.entry for x in lots) + add_pts
                        if hi >= need:
                            lots.append(Lot(need, layer_sz))
                            fees += layer_sz * CT * need * fee
                        else:
                            break

            def sl() -> bool:
                nonlocal lots, fees, realized, exit_why
                full = len(lots) >= max_open
                if not sl_always and not no_add and not full:
                    return False
                if no_add and not sl_always and len(lots) < 1:
                    return False
                a = avg_px(lots)
                if side == "buy":
                    slpx = a - sl_pts
                    if lo <= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * fee
                        realized += sum((slpx - x.entry) * CT * x.sz for x in lots)
                        lots = []
                        exit_why = "sl"
                        return True
                else:
                    slpx = a + sl_pts
                    if hi >= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * fee
                        realized += sum((x.entry - slpx) * CT * x.sz for x in lots)
                        lots = []
                        exit_why = "sl"
                        return True
                return False

            if adverse:
                adds()
                if sl():
                    break
                if tps():
                    break
                if sl():
                    break
            else:
                if tps():
                    break
                if sl():
                    break
                adds()
                if sl():
                    break
            j += 1

        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(x.sz for x in lots) * CT * cl * fee
            realized += sum(((cl - x.entry) if side == "buy" else (x.entry - cl)) * CT * x.sz for x in lots)
            if exit_why not in ("tp_all", "sl"):
                exit_why = "time"

        pnl = realized - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak > 0 else 0)
        if eq < 30:
            # blown
            break
        trades.append({"exit_why": exit_why, "pnl": pnl})
        cool_left = cool
        i = max(j, i + 1) + 1

    n = len(trades)
    days = max(len(candles) / 1440.0, 1e-9)
    wins = sum(1 for t in trades if t["pnl"] > 0)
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
        "pnl": round(sum(t["pnl"] for t in trades), 2),
        "dd": round(max_dd, 2),
        "by_exit": by,
    }


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))[-(14 * 1440) :]
    print("bars", len(rows))
    biases = {
        "both": cmp.bias_none(rows),
        "macd5": cmp.bias_macd(rows, 5),
        "price5": cmp.bias_price_ema(rows, 5, 20),
    }

    # Focused: must hit frequency; maker/mid fee critical
    fees = [0.0002, 0.0003, 0.0005]
    tps = [5.0, 6.0, 8.0]
    sls = [8.0, 10.0, 12.0, 15.0]
    holds = [45, 60, 90]
    cools = [1, 2]
    adds_opts = [
        {"no_add": True, "max_adds": 0, "add_pts": 10.0, "sl_always": True},
        {"no_add": False, "max_adds": 1, "add_pts": 8.0, "sl_always": False},
        {"no_add": False, "max_adds": 2, "add_pts": 10.0, "sl_always": False},
    ]
    m1_modes = ["ema", "either"]
    atr_gates = [(0.0, 9999.0), (1.5, 9999.0)]

    hits = []
    near = []
    tested = 0
    for bias_name, fee, tp, hold, cool, addcfg, m1, atrg in itertools.product(
        biases.keys(),
        fees,
        tps,
        holds,
        cools,
        adds_opts,
        m1_modes,
        atr_gates,
    ):
        if fee >= 0.0005 and tp <= 5 and addcfg["max_adds"] >= 2:
            continue
        for sl in sls:
            if addcfg["no_add"]:
                if sl < tp * 0.8 or sl > tp * 2.2:
                    continue
            else:
                if sl < tp:
                    continue
            tested += 1
            w = run(
                rows,
                biases[bias_name],
                add_pts=addcfg["add_pts"],
                tp_pts=tp,
                sl_pts=sl,
                max_adds=addcfg["max_adds"],
                max_hold=hold,
                cool=cool,
                fee=fee,
                no_add=addcfg["no_add"],
                sl_always=addcfg["sl_always"] or addcfg["no_add"],
                min_atr=atrg[0],
                max_atr=atrg[1],
                m1_mode=m1,
            )
            cfg = {
                "bias": bias_name,
                "fee": fee,
                "tp": tp,
                "sl": sl,
                "hold": hold,
                "cool": cool,
                "m1": m1,
                "atr": atrg,
                **addcfg,
            }
            row = {**cfg, **w}
            if w["per_day"] >= 20 and w["pnl"] > 0:
                hits.append(row)
            elif w["per_day"] >= 18 and w["pnl"] > -8:
                near.append(row)

            if tested % 200 == 0:
                print(f"... tested {tested} hits={len(hits)}")

    hits.sort(key=lambda x: (x["pnl"], x["per_day"]), reverse=True)
    near.sort(key=lambda x: (x["pnl"], x["per_day"]), reverse=True)
    # also keep top by pnl among >=20/day even if negative for reference
    print(f"tested≈{tested} hits={len(hits)} near={len(near)}")
    print("\n=== HITS (>=20/day & pnl>0) ===")
    for r in hits[:15]:
        print(
            f"pnl={r['pnl']:6.1f} /d={r['per_day']:5.1f} win={r['win']:5.1f}% dd={r['dd']:5.1f}% "
            f"bias={r['bias']} fee={r['fee']} tp={r['tp']} sl={r['sl']} hold={r['hold']} "
            f"cool={r['cool']} m1={r['m1']} adds={r['max_adds']} no_add={r['no_add']} atr={r['atr']}"
        )
    if not hits:
        print("(none)")
        print("\n=== NEAR ===")
        for r in near[:15]:
            print(
                f"pnl={r['pnl']:6.1f} /d={r['per_day']:5.1f} win={r['win']:5.1f}% "
                f"bias={r['bias']} fee={r['fee']} tp={r['tp']} sl={r['sl']} hold={r['hold']} "
                f"m1={r['m1']} adds={r['max_adds']}"
            )

    OUT.write_text(
        json.dumps({"tested": tested, "hits": hits[:40], "near": near[:40]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
