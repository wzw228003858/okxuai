#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Push known maker-profitable region to >=20/day while staying green."""
from __future__ import annotations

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
OUT = ROOT / "runs" / "backtest_eth_profit_20d.json"
CT = 0.1


@dataclass
class Lot:
    entry: float
    sz: float


def avg_px(lots):
    n = sum(l.entry * l.sz for l in lots)
    s = sum(l.sz for l in lots)
    return n / s if s else 0.0


def run_v2(
    candles,
    bias,
    *,
    add_pts=10.0,
    tp_pts=5.0,
    sl_pts=20.0,
    max_adds=3,
    max_hold=180,
    cool=3,
    fee=0.0002,
    m1="ema",
    time_only_if_loss=False,
    soft_tp=None,
    min_atr=0.0,
    equity0=242.0,
    risk_frac=0.008,
    margin_cap_frac=0.12,
    min_equity=50.0,
):
    eq = equity0
    cool_left = 0
    trades = []
    i = 40
    peak = eq
    max_dd = 0.0
    max_open = 1 + max_adds

    while i < len(candles) - 2:
        if eq < min_equity:
            break
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        ts = int(candles[i][0])
        b = bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        closes = [float(c[4]) for c in win]
        if len(closes) < 15 or b not in ("buy", "sell", "both"):
            i += 1
            continue
        # rough atr
        highs = [float(c[2]) for c in win]
        lows = [float(c[3]) for c in win]
        atr = sum(highs[-k] - lows[-k] for k in range(1, 15)) / 14.0
        if atr < min_atr:
            i += 1
            continue

        ef, es = _ema(closes, 5), _ema(closes, 13)
        c0, c1, c2 = closes[-1], closes[-2], closes[-3]
        o0 = float(win[-1][1])

        def want(side):
            if m1 == "ema":
                return (ef[-1] >= es[-1] and c0 >= c1) if side == "buy" else (ef[-1] <= es[-1] and c0 <= c1)
            if m1 == "mom":
                return (c0 > c1 > c2 or (c0 > o0 and c0 > c1)) if side == "buy" else (
                    c0 < c1 < c2 or (c0 < o0 and c0 < c1)
                )
            return (
                (ef[-1] >= es[-1] and c0 >= c1) or (c0 > c1 > c2)
                if side == "buy"
                else (ef[-1] <= es[-1] and c0 <= c1) or (c0 < c1 < c2)
            )

        side = None
        if b == "both":
            if want("buy") and not want("sell"):
                side = "buy"
            elif want("sell") and not want("buy"):
                side = "sell"
        elif b in ("buy", "sell") and want(b):
            side = b
        if not side:
            i += 1
            continue

        entry = float(candles[i + 1][1])
        layer_sz = float(
            size_contracts(
                equity=max(eq, min_equity),
                last=entry,
                sl_pts=add_pts * max_adds + sl_pts,
                risk_frac=risk_frac,
                lever=10.0,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap_frac,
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
                # optional: only force close if losing
                a = avg_px(lots)
                upl = ((a - entry) if False else 0)  # noqa
                raw_now = sum(
                    ((float(candles[j][4]) - x.entry) if side == "buy" else (x.entry - float(candles[j][4])))
                    * CT
                    * x.sz
                    for x in lots
                )
                if time_only_if_loss and raw_now > 0:
                    # extend hold another max_hold/2 once
                    if held < max_hold + max_hold // 2:
                        held += 1
                        j += 1
                        continue
                exit_why = "time"
                break
            bar = candles[j]
            op, hi, lo, cl = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            adverse = (side == "buy" and cl < op) or (side == "sell" and cl > op)

            def tps():
                nonlocal lots, fees, realized, exit_why
                remain = []
                for lot in lots:
                    if side == "buy":
                        tp_px = lot.entry + tp_pts
                        soft = lot.entry + soft_tp if soft_tp else None
                        hit = hi >= tp_px or (soft is not None and hi >= soft)
                        px = tp_px if hi >= tp_px else soft
                    else:
                        tp_px = lot.entry - tp_pts
                        soft = lot.entry - soft_tp if soft_tp else None
                        hit = lo <= tp_px or (soft is not None and lo <= soft)
                        px = tp_px if lo <= tp_px else soft
                    if hit and px is not None:
                        fees += lot.sz * CT * px * fee
                        realized += ((px - lot.entry) if side == "buy" else (lot.entry - px)) * CT * lot.sz
                    else:
                        remain.append(lot)
                lots = remain
                if not lots:
                    exit_why = "tp_all"
                    return True
                return False

            def adds():
                nonlocal lots, fees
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

            def sl():
                nonlocal lots, fees, realized, exit_why
                if len(lots) < max_open:
                    return False
                a = avg_px(lots)
                if side == "buy":
                    slpx = a - sl_pts
                    if lo <= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * fee
                        realized += sum((slpx - x.entry) * CT * x.sz for x in lots)
                        lots, exit_why = [], "sl"
                        return True
                else:
                    slpx = a + sl_pts
                    if hi >= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * fee
                        realized += sum((x.entry - slpx) * CT * x.sz for x in lots)
                        lots, exit_why = [], "sl"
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
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append({"pnl": pnl, "exit_why": exit_why})
        cool_left = cool
        i = max(j, i + 1) + 1

    n = len(trades)
    days = max(len(candles) / 1440.0, 1e-9)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    return {
        "n": n,
        "per_day": round(n / days, 2),
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(sum(t["pnl"] for t in trades), 2),
        "dd": round(max_dd, 2),
    }


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))[-(14 * 1440) :]
    both = cmp.bias_none(rows)
    print("bars", len(rows), flush=True)

    experiments = []
    # recreate prior green baseline
    experiments.append(("基线maker_hold180_cool3_tp5", dict(fee=0.0002, tp_pts=5, sl_pts=20, max_adds=3, max_hold=180, cool=3, m1="ema")))
    # push frequency
    for cool in (0, 1, 2):
        for hold in (120, 150, 180):
            for m1 in ("ema", "either"):
                for tp, sl in ((5, 20), (6, 18), (8, 20), (5, 15)):
                    experiments.append(
                        (
                            f"c{cool}_h{hold}_{m1}_tp{tp}_sl{sl}",
                            dict(fee=0.0002, tp_pts=tp, sl_pts=sl, max_adds=3, max_hold=hold, cool=cool, m1=m1),
                        )
                    )
    # time_only_if_loss
    for cool in (1, 2):
        for hold in (90, 120, 150):
            experiments.append(
                (
                    f"toloss_c{cool}_h{hold}",
                    dict(
                        fee=0.0002,
                        tp_pts=5,
                        sl_pts=20,
                        max_adds=3,
                        max_hold=hold,
                        cool=cool,
                        m1="either",
                        time_only_if_loss=True,
                    ),
                )
            )
    # soft tp
    for soft in (3.0, 4.0):
        experiments.append(
            (
                f"soft{soft}_c1_h150",
                dict(fee=0.0002, tp_pts=5, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either", soft_tp=soft),
            )
        )
    # fewer adds for speed recycle
    for max_adds in (1, 2, 3):
        experiments.append(
            (
                f"adds{max_adds}_c1_h150_tp6",
                dict(fee=0.0002, tp_pts=6, sl_pts=18, max_adds=max_adds, max_hold=150, cool=1, m1="either"),
            )
        )
    # mid fee check on best candidates later
    for fee in (0.00025, 0.0003):
        experiments.append(
            (
                f"fee{fee}_c1_h150_either",
                dict(fee=fee, tp_pts=5, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either"),
            )
        )

    hits, rows_out = [], []
    seen = set()
    for name, kw in experiments:
        key = json.dumps(kw, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        w = run_v2(rows, both, **kw)
        row = {"name": name, **kw, **w}
        rows_out.append(row)
        tag = "HIT" if w["per_day"] >= 20 and w["pnl"] > 0 else ("OK20" if w["per_day"] >= 20 else "")
        if tag == "HIT":
            hits.append(row)
        if tag or "基线" in name:
            print(
                f"{tag:4} {name:40s} pnl={w['pnl']:7.2f} /d={w['per_day']:5.1f} win={w['win']:5.1f}% dd={w['dd']:5.1f}",
                flush=True,
            )

    hits.sort(key=lambda x: x["pnl"], reverse=True)
    rows_out.sort(key=lambda x: (x["pnl"] if x["per_day"] >= 20 else -9999, x["pnl"]), reverse=True)
    print(f"\nHIT count={len(hits)}", flush=True)
    for r in hits[:15]:
        print(r["name"], r["pnl"], r["per_day"], r["win"], r["dd"], flush=True)

    # top among >=20 regardless
    top20 = [r for r in rows_out if r["per_day"] >= 20]
    top20.sort(key=lambda x: x["pnl"], reverse=True)
    print("\nBest >=20/d (may be red):", flush=True)
    for r in top20[:10]:
        print(f"  pnl={r['pnl']:7.2f} /d={r['per_day']:5.1f} {r['name']}", flush=True)

    OUT.write_text(json.dumps({"hits": hits, "top20": top20[:30], "all": rows_out}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
