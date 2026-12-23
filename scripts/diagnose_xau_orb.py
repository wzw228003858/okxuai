#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose XAU ORB: why 90d PnL < 60d PnL (earlier segment loses)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from search_xau_orb import make_orb_fast  # noqa: E402
import search_xau_native as base  # noqa: E402
from okxuai.xau_scalp import size_contracts  # noqa: E402
from search_xau_native import Pos, CT, FEE, EQ  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "diagnose_xau_orb.json"

base.CT = 0.001


def sim_trades(
    candles,
    signal_fn,
    *,
    max_hold=360,
    cool=45,
    risk_frac=0.03,
    margin_cap=0.5,
    lever=10.0,
    equity0=500.0,
):
    """Same as base.sim but return per-trade detail with ts."""
    eq = equity0
    cool_left = 0
    trades = []
    i = 80
    pos = None
    held = 0
    while i < len(candles) - 2:
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        bar = candles[i]
        hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
        ts = int(bar[0])
        if pos is not None:
            held += 1
            exit_px = why = None
            stop = pos.trail if pos.trail is not None else pos.sl
            if pos.trail is not None:
                if pos.side == "buy":
                    pos.trail = max(pos.trail, hi - (pos.entry - pos.sl))
                else:
                    dist = pos.sl - pos.entry
                    pos.trail = min(pos.trail, lo + dist)
                stop = pos.trail
            if pos.side == "buy":
                if hi >= pos.tp:
                    exit_px, why = pos.tp, "tp"
                elif lo <= stop:
                    exit_px, why = stop, "sl"
            else:
                if lo <= pos.tp:
                    exit_px, why = pos.tp, "tp"
                elif hi >= stop:
                    exit_px, why = stop, "sl"
            if exit_px is None and held >= max_hold:
                exit_px, why = cl, "time"
            if exit_px is not None:
                fee_out = pos.sz * CT * exit_px * FEE
                fee_in = pos.sz * CT * pos.entry * FEE
                raw = ((exit_px - pos.entry) if pos.side == "buy" else (pos.entry - exit_px)) * CT * pos.sz
                pnl = raw - fee_in - fee_out
                eq += pnl
                trades.append(
                    {
                        "entry_ts": pos_entry_ts,
                        "exit_ts": ts,
                        "side": pos.side,
                        "entry": pos.entry,
                        "exit": exit_px,
                        "sz": pos.sz,
                        "pnl": pnl,
                        "why": why,
                        "held": held,
                        "eq": eq,
                    }
                )
                pos = None
                held = 0
                cool_left = cool
                i += 1
                continue
            i += 1
            continue
        sig = signal_fn(i, candles)
        if not sig:
            i += 1
            continue
        side, entry, sl, tp, trail = sig
        sl_pts = abs(entry - sl)
        sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=entry,
                sl_pts=max(sl_pts, 2.0),
                risk_frac=risk_frac,
                lever=lever,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap,
            )
        )
        pos = Pos(side=side, entry=entry, sz=sz, sl=sl, tp=tp, trail=trail)
        pos_entry_ts = ts
        held = 0
        i += 1
    return trades


def day_key(ts_ms):
    return ts_ms // 86400000


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    # use full ~90d and also check if we have 120d
    n = len(rows)
    print(f"bars={n} days≈{n/1440:.1f}", flush=True)

    for label, nbar in [("90d", 90 * 1440), ("120d", min(n, 120 * 1440)), ("all", n)]:
        w = rows[-nbar:]
        px0, px1 = float(w[0][4]), float(w[-1][4])
        print(f"\n=== {label} open={px0:.1f} close={px1:.1f} ret={(px1/px0-1)*100:.1f}% ===", flush=True)
        sig = make_orb_fast(w, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True)
        trades = sim_trades(w, sig, risk_frac=0.03, margin_cap=0.5)
        total = sum(t["pnl"] for t in trades)
        print(f"n={len(trades)} pnl={total:.1f}", flush=True)

        # segment by 30d chunks from end
        end_ts = int(w[-1][0])
        segs = defaultdict(list)
        for t in trades:
            days_ago = (end_ts - t["entry_ts"]) / 86400000
            bucket = int(days_ago // 30)  # 0=most recent 30d
            segs[bucket].append(t)
        for b in sorted(segs):
            xs = segs[b]
            pnl = sum(x["pnl"] for x in xs)
            wins = sum(1 for x in xs if x["pnl"] > 0)
            buys = [x for x in xs if x["side"] == "buy"]
            sells = [x for x in xs if x["side"] == "sell"]
            lo = b * 30
            hi = (b + 1) * 30
            print(
                f"  days-{hi:3d}..-{lo:3d}: n={len(xs):3d} pnl={pnl:7.1f} "
                f"wr={wins/len(xs)*100:5.1f}% buy_n={len(buys)} buy_pnl={sum(x['pnl'] for x in buys):6.1f} "
                f"sell_n={len(sells)} sell_pnl={sum(x['pnl'] for x in sells):6.1f}",
                flush=True,
            )

        # why breakdown
        from collections import Counter
        print("  exit:", dict(Counter(t["why"] for t in trades)), flush=True)
        for side in ("buy", "sell"):
            xs = [t for t in trades if t["side"] == side]
            if not xs:
                continue
            print(
                f"  {side}: n={len(xs)} pnl={sum(t['pnl'] for t in xs):.1f} "
                f"wr={sum(1 for t in xs if t['pnl']>0)/len(xs)*100:.1f}% "
                f"avg={sum(t['pnl'] for t in xs)/len(xs):.2f}",
                flush=True,
            )

        # worst 10
        worst = sorted(trades, key=lambda t: t["pnl"])[:8]
        print("  worst:", flush=True)
        for t in worst:
            print(
                f"    {t['side']} pnl={t['pnl']:.2f} why={t['why']} "
                f"entry={t['entry']:.1f} exit={t['exit']:.1f} held={t['held']}",
                flush=True,
            )

    # rolling 30d realized pnl along 120d
    w = rows[-min(n, 120 * 1440) :]
    sig = make_orb_fast(w, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True)
    trades = sim_trades(w, sig, risk_frac=0.03, margin_cap=0.5)
    end_ts = int(w[-1][0])
    # cumulative from oldest
    trades_sorted = sorted(trades, key=lambda t: t["entry_ts"])
    cum = 0.0
    print("\n=== cumulative from oldest (120d window) ===", flush=True)
    markers = {30, 60, 90, 120}
    start_ts = int(w[0][0])
    for t in trades_sorted:
        cum += t["pnl"]
        days_from_start = (t["entry_ts"] - start_ts) / 86400000
        # print at ~30d boundaries
    # print cum at end of each 30d block from start
    for mark in (30, 60, 90, 120):
        cut = start_ts + mark * 86400000
        sub = [t for t in trades_sorted if t["entry_ts"] < cut]
        print(f"  first {mark}d trades: n={len(sub)} pnl={sum(t['pnl'] for t in sub):.1f}", flush=True)

    # compare window PnL: 0-30, 30-60, 60-90, 90-120 from end
    print("\n=== isolated window PnL (fresh equity each) ===", flush=True)
    for lo, hi in [(0, 30), (30, 60), (60, 90), (90, 120)]:
        # slice bars for that period from end
        if hi * 1440 > len(rows):
            continue
        end_i = len(rows) - lo * 1440
        start_i = len(rows) - hi * 1440
        if start_i < 0:
            start_i = 0
        chunk = rows[start_i:end_i]
        if len(chunk) < 1000:
            continue
        # need warmup: prepend 2d before
        warm = rows[max(0, start_i - 2 * 1440) : end_i]
        sig = make_orb_fast(warm, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True)
        # only count trades with entry in chunk
        chunk_start_ts = int(chunk[0][0])
        trades = sim_trades(warm, sig, risk_frac=0.03, margin_cap=0.5)
        trades = [t for t in trades if t["entry_ts"] >= chunk_start_ts]
        px0, px1 = float(chunk[0][4]), float(chunk[-1][4])
        print(
            f"  -{hi}..-{lo}d: n={len(trades)} pnl={sum(t['pnl'] for t in trades):7.1f} "
            f"gold {px0:.0f}->{px1:.0f} ({(px1/px0-1)*100:+.1f}%) "
            f"buy={sum(t['pnl'] for t in trades if t['side']=='buy'):.1f} "
            f"sell={sum(t['pnl'] for t in trades if t['side']=='sell'):.1f}",
            flush=True,
        )

    report = {"note": "see stdout"}
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
