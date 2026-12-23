#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Friend curve on XAU (gold): HF open/close, daily net equity ~5%, almost all days green.

Confirmed: gold futures/swap, many trades win+lose, 5% = daily combined equity return.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
from search_friend_curve import sim_eth_soft_eod, summarize_eod, day_id, JUN1, EQ0  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402

OUT = ROOT / "runs" / "search_friend_xau_daily.json"
REC = ROOT / "runs" / "recommend_friend_xau_daily.json"


def fill_calendar(eod: dict, start_ts: int, end_ts: int, equity0: float):
    """Ensure every calendar day from start→end has an equity (carry forward)."""
    d0 = day_id(start_ts)
    d1 = day_id(end_ts)
    out = {}
    eq = equity0
    for d in range(d0, d1 + 1):
        if d in eod:
            eq = eod[d]
        out[d] = eq
    return out


def sim_xau_eod(candles, bias, **kw):
    eng.CT = 0.001  # XAU
    # monkeypatch: sim_eth_soft_eod hardcodes eng.CT=0.1 at start — override after by wrapping
    # We'll patch by calling a local copy with CT=0.001
    return _sim_soft_eod_ct(candles, bias, ct=0.001, **kw)


def _sim_soft_eod_ct(
    candles,
    bias,
    *,
    ct,
    soft_tp,
    tp_pts,
    add_pts,
    sl_pts,
    max_adds,
    max_hold,
    cool,
    m1,
    risk_frac,
    margin_cap,
    lever,
    equity0=EQ0,
    start_ts=JUN1,
):
    from okxuai.xau_scalp import size_contracts, _ema
    from search_eth_profit_20 import Lot, avg_px

    FEE = 0.0002
    CT = ct
    eq = equity0
    cool_left = 0
    i = 40
    eod = {}
    n_tr = 0
    n_win = 0
    peak = eq
    max_dd = 0.0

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
            eod[day_id(int(bar[0]))] = eq + realized - fees
            j += 1

        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(x.sz for x in lots) * CT * cl * FEE
            realized += sum(((cl - x.entry) if side == "buy" else (x.entry - cl)) * CT * x.sz for x in lots)

        pnl = realized - fees
        eq += pnl
        n_tr += 1
        if pnl > 0:
            n_win += 1
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        eod[day_id(int(candles[min(j, len(candles) - 1)][0]))] = eq
        cool_left = cool
        i = max(j, i + 1) + 1

    # fill calendar
    end_ts = int(candles[-1][0])
    eod_full = fill_calendar(eod, start_ts, end_ts, equity0)
    st = summarize_eod(eod_full, equity0)
    st["n_trades"] = n_tr
    st["trade_wr"] = round(n_win / n_tr * 100, 1) if n_tr else 0
    st["per_day"] = round(n_tr / max(st["n_cal_days"], 1), 1)
    st["dd"] = round(max_dd, 1)
    return st


def main() -> int:
    xau = json.loads((ROOT / "data/candles/XAU_USDT_SWAP_1m.json").read_text(encoding="utf-8"))
    warm = [r for r in xau if int(r[0]) >= JUN1 - 7 * 86400000]
    print(f"XAU since Jun1≈{sum(1 for r in warm if int(r[0])>=JUN1)/1440:.1f}d eq={EQ0}", flush=True)

    biases = {
        "both": {int(r[0]): "both" for r in warm},
        "1h": cmp.bias_ema_regime(warm, 60),
        "15m": cmp.bias_ema_regime(warm, 15),
        "none_map": cmp.bias_none(warm),
    }

    cfgs = []
    # XAU point scale ~3x ETH
    for bias in biases:
        for soft, tp in ((10, 15), (12, 18), (14, 18), (15, 22), (18, 25), (8, 14)):
            for add in (10, 12, 15, 18):
                for sl in (30, 40, 50, 60):
                    if sl < tp * 1.5:
                        continue
                    for max_adds in (1, 2, 3):
                        for hold, cool in ((90, 0), (120, 1), (150, 1), (180, 2)):
                            for risk, mcap, lever in (
                                (0.02, 0.4, 10),
                                (0.03, 0.5, 10),
                                (0.05, 0.65, 12),
                                (0.08, 0.8, 15),
                                (0.10, 0.9, 20),
                            ):
                                cfgs.append(
                                    dict(
                                        bias=bias,
                                        soft_tp=float(soft),
                                        tp_pts=float(tp),
                                        add_pts=float(add),
                                        sl_pts=float(sl),
                                        max_adds=max_adds,
                                        max_hold=hold,
                                        cool=cool,
                                        m1="either",
                                        risk_frac=risk,
                                        margin_cap=mcap,
                                        lever=lever,
                                    )
                                )

    step = max(1, len(cfgs) // 350)
    cfgs = cfgs[::step]
    print(f"cfgs={len(cfgs)} (from denser grid step={step})", flush=True)

    hits = []
    for i, kw in enumerate(cfgs, 1):
        try:
            st = sim_xau_eod(warm, biases[kw["bias"]], **{k: v for k, v in kw.items() if k != "bias"})
        except Exception:
            continue
        if st.get("n_cal_days", 0) < 30 or st.get("n_trades", 0) < 50:
            continue
        # friend targets
        st["friend_like"] = st["red"] <= 1 and st["avg_ret"] >= 3.0 and st["green_rate"] >= 95
        st["near"] = st["red"] <= 5 and st["avg_ret"] >= 1.5 and st["green_rate"] >= 85
        st["score"] = round(
            st["green_rate"] * 2
            + st["avg_ret"] * 20
            - st["red"] * 10
            - st.get("dd", 0) * 0.4
            + min(st.get("per_day", 0), 30) * 0.5
            + (80 if st["friend_like"] else 0)
            + (40 if st["near"] else 0),
            2,
        )
        hits.append({**kw, **st})
        if i % 30 == 0 and hits:
            b = max(hits, key=lambda x: x["score"])
            print(
                f"... {i}/{len(cfgs)} hits={len(hits)} best G{b['green_rate']}% avg{b['avg_ret']} "
                f"red{b['red']} pd{b['per_day']} like={b['friend_like']}",
                flush=True,
            )

    hits.sort(key=lambda x: (x["friend_like"], x["near"], x["score"], x["avg_ret"]), reverse=True)
    print("\n=== TOP XAU HF daily ===", flush=True)
    for h in hits[:25]:
        print(
            f"like={h['friend_like']} near={h['near']} G={h['green_rate']}% avg={h['avg_ret']} "
            f"red={h['red']}/{h['n_cal_days']} pd={h['per_day']} ge5={h['days_ge_5']} "
            f"pnl={h['pnl']} dd={h['dd']} wr={h['trade_wr']} "
            f"{h['bias']} soft{h['soft_tp']}/tp{h['tp_pts']} r{h['risk_frac']} L{h['lever']}",
            flush=True,
        )

    friend = [h for h in hits if h["friend_like"]]
    near = [h for h in hits if h["near"]]
    # also: maximize avg_ret among green_rate>=70
    high_avg = [h for h in hits if h["green_rate"] >= 70]
    best_avg = max(high_avg, key=lambda x: x["avg_ret"]) if high_avg else (hits[0] if hits else None)

    report = {
        "asset": "XAU-USDT-SWAP (gold)",
        "equity0": EQ0,
        "style": "HF soft-avg open/close, daily net equity",
        "n_cfgs": len(cfgs),
        "n_hits": len(hits),
        "n_friend_like": len(friend),
        "n_near": len(near),
        "top": hits[:40],
        "best": hits[0] if hits else None,
        "best_avg_among_ge70green": best_avg,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "name": "friend_xau_daily_5pct",
                "live": False,
                "understood": "黄金、频繁开平、单笔有亏有赢、日终权益综合约+5%、几乎全日绿",
                "found_friend_like": len(friend) > 0,
                "found_near": len(near) > 0,
                "best_effort": hits[0] if hits else None,
                "best_avg_ge70green": best_avg,
                "verdict": (
                    "XAU 高频软补仓网格仍未复现「日均~5%且红盘≤1天」。"
                    if not friend
                    else "找到近似配置，需防过拟合"
                ),
                "prior_freq_note": "此前≥5单/天满年搜索亦无全绿（见 recommend_xau_freq.json）",
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nfriend_like={len(friend)} near={len(near)}", flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
