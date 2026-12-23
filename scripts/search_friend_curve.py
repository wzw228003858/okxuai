#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Search auto strategies for friend-like curve: equity daily ~5%, almost all days green.

Period: 2026-06-01 → cache end, equity0=4500, no deposit. Calendar-day equity return.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import search_eth_profit_20 as eng  # noqa: E402
import compare_eth_indicators as cmp  # noqa: E402
from okxuai.xau_scalp import size_contracts, _ema  # noqa: E402
from search_eth_profit_20 import Lot, avg_px  # noqa: E402

OUT = ROOT / "runs" / "search_friend_curve.json"
REC = ROOT / "runs" / "recommend_friend_curve.json"
EQ0 = 4500.0
JUN1 = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)
FEE = 0.0002


def day_id(ts_ms: int) -> int:
    return ts_ms // 86400000


def summarize_eod(eod_eq: dict, equity0=EQ0):
    """eod_eq: day -> equity at end of that day (after that day's bars)."""
    days = sorted(eod_eq)
    if not days:
        return {"n_cal_days": 0}
    rows = []
    prev = equity0
    # fill from first trade day; also need full calendar from JUN1
    for d in days:
        eq = eod_eq[d]
        pnl = eq - prev
        ret = pnl / prev * 100 if prev else 0
        rows.append({"day": d, "eq": round(eq, 2), "pnl": round(pnl, 2), "ret_pct": round(ret, 2)})
        prev = eq
    green = sum(1 for r in rows if r["pnl"] > 0)
    red = sum(1 for r in rows if r["pnl"] < 0)
    flat = sum(1 for r in rows if r["pnl"] == 0)
    rets = [r["ret_pct"] for r in rows]
    worst = min(rows, key=lambda x: x["pnl"]) if rows else None
    return {
        "n_cal_days": len(rows),
        "green": green,
        "red": red,
        "flat": flat,
        "green_rate": round(green / len(rows) * 100, 1) if rows else 0,
        "avg_ret": round(sum(rets) / len(rets), 2) if rets else 0,
        "med_ret": round(sorted(rets)[len(rets) // 2], 2) if rets else 0,
        "days_ge_5": sum(1 for r in rets if r >= 5),
        "days_ge_3": sum(1 for r in rets if r >= 3),
        "pnl": round(rows[-1]["eq"] - equity0, 1),
        "ret_pct": round((rows[-1]["eq"] - equity0) / equity0 * 100, 1),
        "equity1": rows[-1]["eq"],
        "worst": worst,
        "friend_like": green >= len(rows) - 1 and red <= 1 and (sum(rets) / len(rets) >= 3 if rets else False),
        "near_friend": red <= 3 and (sum(rets) / len(rets) >= 2 if rets else False) and green / len(rows) >= 0.9,
    }


def sim_eth_soft_eod(
    candles,
    bias,
    *,
    soft_tp=3.5,
    tp_pts=5.0,
    add_pts=10.0,
    sl_pts=20.0,
    max_adds=3,
    max_hold=150,
    cool=1,
    m1="either",
    risk_frac=0.03,
    margin_cap=0.5,
    lever=10.0,
    equity0=EQ0,
    start_ts=JUN1,
):
    """Like eng.run_v2 but track end-of-day equity (realized only; flat overnight = carry)."""
    eng.CT = 0.1
    CT = 0.1
    eq = equity0
    cool_left = 0
    i = 40
    eod = {}
    n_tr = 0
    peak = eq
    max_dd = 0.0

    # start index at start_ts
    while i < len(candles) and int(candles[i][0]) < start_ts:
        i += 1
    if i < 40:
        i = 40

    while i < len(candles) - 2:
        ts = int(candles[i][0])
        d = day_id(ts)
        if eq < 50:
            break
        if cool_left > 0:
            cool_left -= 1
            eod[d] = eq
            i += 1
            continue

        b = bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        closes = [float(c[4]) for c in win]
        if len(closes) < 15 or b not in ("buy", "sell", "both"):
            eod[d] = eq
            i += 1
            continue
        ef, es = _ema(closes, 5), _ema(closes, 13)
        c0, c1, c2 = closes[-1], closes[-2], closes[-3]
        o0 = float(win[-1][1])

        def want(side):
            if m1 == "ema":
                return (ef[-1] >= es[-1] and c0 >= c1) if side == "buy" else (ef[-1] <= es[-1] and c0 <= c1)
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
            eod[d] = eq
            i += 1
            continue

        entry = float(candles[i + 1][1])
        layer_sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=entry,
                sl_pts=add_pts * max_adds + sl_pts,
                risk_frac=risk_frac,
                lever=lever,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap,
            )
        )
        lots = [Lot(entry, layer_sz)]
        fees = layer_sz * CT * entry * FEE
        realized = 0.0
        held = 0
        j = i + 1
        max_open = 1 + max_adds

        while j < len(candles) and lots:
            bar = candles[j]
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            held += 1
            # TP
            remain = []
            for lot in lots:
                if side == "buy":
                    hard = lot.entry + tp_pts
                    soft = lot.entry + soft_tp if soft_tp else None
                    hit = hi >= hard or (soft is not None and hi >= soft)
                    px = hard if hi >= hard else soft
                else:
                    hard = lot.entry - tp_pts
                    soft = lot.entry - soft_tp if soft_tp else None
                    hit = lo <= hard or (soft is not None and lo <= soft)
                    px = hard if lo <= hard else soft
                if hit and px is not None:
                    fees += lot.sz * CT * px * FEE
                    realized += ((px - lot.entry) if side == "buy" else (lot.entry - px)) * CT * lot.sz
                else:
                    remain.append(lot)
            lots = remain
            if not lots:
                break
            if len(lots) < max_open:
                if side == "buy":
                    need = min(x.entry for x in lots) - add_pts
                    if lo <= need:
                        lots.append(Lot(need, layer_sz))
                        fees += layer_sz * CT * need * FEE
                else:
                    need = max(x.entry for x in lots) + add_pts
                    if hi >= need:
                        lots.append(Lot(need, layer_sz))
                        fees += layer_sz * CT * need * FEE
            if len(lots) >= max_open:
                a = avg_px(lots)
                if side == "buy":
                    slpx = a - sl_pts
                    if lo <= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * FEE
                        realized += sum((slpx - x.entry) * CT * x.sz for x in lots)
                        lots = []
                        break
                else:
                    slpx = a + sl_pts
                    if hi >= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * FEE
                        realized += sum((x.entry - slpx) * CT * x.sz for x in lots)
                        lots = []
                        break
            if held >= max_hold:
                fees += sum(x.sz for x in lots) * CT * cl * FEE
                realized += sum(((cl - x.entry) if side == "buy" else (x.entry - cl)) * CT * x.sz for x in lots)
                lots = []
                break
            # mark eod while in trade
            eod[day_id(int(bar[0]))] = eq + realized - fees  # floating approx using realized so far only
            j += 1

        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(x.sz for x in lots) * CT * cl * FEE
            realized += sum(((cl - x.entry) if side == "buy" else (x.entry - cl)) * CT * x.sz for x in lots)
            lots = []

        pnl = realized - fees
        eq += pnl
        n_tr += 1
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        eod[day_id(int(candles[min(j, len(candles) - 1)][0]))] = eq
        cool_left = cool
        i = max(j, i + 1) + 1

    st = summarize_eod(eod, equity0)
    st["n_trades"] = n_tr
    st["dd"] = round(max_dd, 1)
    return st


def main() -> int:
    eth = json.loads((ROOT / "data/candles/ETH_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
    warm = [r for r in eth if int(r[0]) >= JUN1 - 7 * 86400000]
    print(f"ETH warm bars={len(warm)} since Jun1≈{sum(1 for r in warm if int(r[0])>=JUN1)/1440:.1f}d", flush=True)

    biases = {
        "none": cmp.bias_none(warm),
        "1h": cmp.bias_ema_regime(warm, 60),
        "15m": cmp.bias_ema_regime(warm, 15),
        "both": {int(r[0]): "both" for r in warm},
    }

    hits = []
    cfgs = []
    for bias_name, bias in biases.items():
        for soft in (2.5, 3.0, 3.5, 4.0):
            for tp in (4.0, 5.0, 6.0):
                if soft >= tp:
                    continue
                for add in (8.0, 10.0, 12.0):
                    for sl in (15.0, 20.0, 25.0):
                        for max_adds in (2, 3):
                            for risk, mcap, lever in (
                                (0.02, 0.35, 10),
                                (0.03, 0.5, 10),
                                (0.05, 0.7, 12),
                                (0.08, 0.85, 15),
                                (0.10, 0.9, 20),
                            ):
                                cfgs.append(
                                    dict(
                                        bias=bias_name,
                                        soft_tp=soft,
                                        tp_pts=tp,
                                        add_pts=add,
                                        sl_pts=sl,
                                        max_adds=max_adds,
                                        risk_frac=risk,
                                        margin_cap=mcap,
                                        lever=lever,
                                        max_hold=120,
                                        cool=1,
                                        m1="either",
                                    )
                                )

    # subsample denser grid
    step = max(1, len(cfgs) // 400)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} step={step}", flush=True)

    for i, kw in enumerate(cfgs, 1):
        bias = biases[kw["bias"]]
        try:
            st = sim_eth_soft_eod(
                warm,
                bias,
                soft_tp=kw["soft_tp"],
                tp_pts=kw["tp_pts"],
                add_pts=kw["add_pts"],
                sl_pts=kw["sl_pts"],
                max_adds=kw["max_adds"],
                max_hold=kw["max_hold"],
                cool=kw["cool"],
                m1=kw["m1"],
                risk_frac=kw["risk_frac"],
                margin_cap=kw["margin_cap"],
                lever=kw["lever"],
            )
        except Exception:
            continue
        if st.get("n_cal_days", 0) < 20:
            continue
        row = {**kw, **st}
        # score: prioritize low red days + high avg ret + high green rate
        row["score"] = round(
            st["green_rate"] * 2
            + st["avg_ret"] * 15
            - st["red"] * 8
            - (st.get("dd") or 0) * 0.5
            + (50 if st["friend_like"] else 0)
            + (25 if st["near_friend"] else 0),
            2,
        )
        hits.append(row)
        if i % 40 == 0:
            best = max(hits, key=lambda x: x["score"]) if hits else None
            print(
                f"... {i}/{len(cfgs)} hits={len(hits)} "
                f"best G{best['green_rate']}% avg{best['avg_ret']} red{best['red']} like={best['friend_like']}",
                flush=True,
            )

    hits.sort(key=lambda x: (x["friend_like"], x["near_friend"], x["score"], x["avg_ret"]), reverse=True)
    print("\n=== TOP ===", flush=True)
    for h in hits[:20]:
        print(
            f"like={h['friend_like']} near={h['near_friend']} G={h['green_rate']}% "
            f"avg={h['avg_ret']} red={h['red']}/{h['n_cal_days']} ge5={h['days_ge_5']} "
            f"pnl={h['pnl']} dd={h.get('dd')} {h['bias']} soft{h['soft_tp']} r{h['risk_frac']} L{h['lever']}",
            flush=True,
        )

    friend = [h for h in hits if h["friend_like"]]
    near = [h for h in hits if h["near_friend"]]
    best = hits[0] if hits else None

    report = {
        "equity0": EQ0,
        "start": "2026-06-01",
        "n_cfgs": len(cfgs),
        "n_hits": len(hits),
        "n_friend_like": len(friend),
        "n_near": len(near),
        "top": hits[:30],
        "best": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    REC.write_text(
        json.dumps(
            {
                "name": "friend_curve_auto",
                "live": False,
                "claim_confirmed": {
                    "equity_daily_pct": True,
                    "no_deposit": True,
                    "automated": True,
                },
                "found_friend_like": len(friend) > 0,
                "found_near": len(near) > 0,
                "best_effort": best,
                "verdict": (
                    "仍未找到「日历日几乎全绿 + 日均约5%」的自动规则策略"
                    if not friend
                    else "找到近似 friend_like 配置（需人工复核过拟合）"
                ),
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("friend_like", len(friend), "near", len(near), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
