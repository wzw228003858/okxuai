#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU London ORB + limited add (补仓) — year stability check."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import make_orb_v3, tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
from okxuai.xau_scalp import size_contracts  # noqa: E402
import search_xau_native as base  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb_add.json"
base.CT = 0.001
CT = 0.001
FEE = 0.0002
EQ = 500.0


@dataclass
class Lot:
    entry: float
    sz: float


def avg_px(lots):
    n = sum(l.entry * l.sz for l in lots)
    s = sum(l.sz for l in lots)
    return n / s if s else 0.0


def sim_orb_add(
    candles,
    *,
    sl_pts=22.0,
    rr=1.2,
    add_pts=12.0,
    max_adds=1,
    soft_rr=None,
    trade_end=16,
    once_per_day=True,
    side_tf=60,
    max_hold=360,
    cool=45,
    risk_frac=0.03,
    margin_cap=0.5,
    equity0=EQ,
):
    """ORB entry with equal-size adds against, TP soft/hard, SL on avg when full."""
    signal = make_orb_v3(
        candles,
        sl_pts=sl_pts,
        rr=rr,
        trade_end=trade_end,
        once_per_day=once_per_day,
        side_tf=side_tf,
        require_tf=True,
    )
    eq = equity0
    cool_left = 0
    trades = []
    i = 120
    peak = eq
    max_dd = 0.0
    max_open = 1 + max_adds

    while i < len(candles) - 2:
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        if eq < 50:
            break
        sig = signal(i, candles)
        if not sig:
            i += 1
            continue
        side, entry, sl0, tp0, _tr = sig
        # size from initial risk
        layer_sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=entry,
                sl_pts=sl_pts + add_pts * max_adds,
                risk_frac=risk_frac,
                lever=10.0,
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
        exit_why = "time"
        soft_pts = sl_pts * soft_rr if soft_rr else None
        hard_pts = sl_pts * rr

        while j < len(candles) and lots:
            if held >= max_hold:
                exit_why = "time"
                break
            bar = candles[j]
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            held += 1

            # TP per lot (hard or soft)
            remain = []
            for lot in lots:
                if side == "buy":
                    hard = lot.entry + hard_pts
                    soft = lot.entry + soft_pts if soft_pts else None
                    hit = hi >= hard or (soft is not None and hi >= soft)
                    px = hard if hi >= hard else soft
                else:
                    hard = lot.entry - hard_pts
                    soft = lot.entry - soft_pts if soft_pts else None
                    hit = lo <= hard or (soft is not None and lo <= soft)
                    px = hard if lo <= hard else soft
                if hit and px is not None:
                    fees += lot.sz * CT * px * FEE
                    realized += ((px - lot.entry) if side == "buy" else (lot.entry - px)) * CT * lot.sz
                else:
                    remain.append(lot)
            lots = remain
            if not lots:
                exit_why = "tp"
                break

            # add against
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

            # SL only when full layers
            if len(lots) >= max_open:
                a = avg_px(lots)
                if side == "buy":
                    slpx = a - sl_pts
                    if lo <= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * FEE
                        realized += sum((slpx - x.entry) * CT * x.sz for x in lots)
                        lots, exit_why = [], "sl"
                        break
                else:
                    slpx = a + sl_pts
                    if hi >= slpx:
                        fees += sum(x.sz for x in lots) * CT * slpx * FEE
                        realized += sum((x.entry - slpx) * CT * x.sz for x in lots)
                        lots, exit_why = [], "sl"
                        break
            j += 1

        if lots:
            cl = float(candles[min(j, len(candles) - 1)][4])
            fees += sum(x.sz for x in lots) * CT * cl * FEE
            realized += sum(((cl - x.entry) if side == "buy" else (x.entry - cl)) * CT * x.sz for x in lots)
            if exit_why not in ("tp", "sl"):
                exit_why = "time"

        pnl = realized - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append({"pnl": pnl, "why": exit_why})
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
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "equity1": round(eq, 2),
    }


def main():
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    wins = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 365)}
    print(f"XAU ORB+add days≈{len(rows)/1440:.1f}", flush=True)

    cfgs = []
    # baseline no add
    cfgs.append(("baseline_rr12", dict(sl_pts=22, rr=1.2, add_pts=99, max_adds=0, soft_rr=None, once_per_day=True, risk_frac=0.03)))
    for max_adds in (1, 2):
        for add in (10, 12, 15, 18, 22):
            for rr in (1.2, 1.5, 1.8):
                for soft_rr in (None, 0.8, 1.0):
                    for risk in (0.02, 0.03):
                        cfgs.append(
                            (
                                f"add{max_adds}_ap{add}_rr{rr}_srr{soft_rr}_r{risk}",
                                dict(
                                    sl_pts=22,
                                    rr=rr,
                                    add_pts=add,
                                    max_adds=max_adds,
                                    soft_rr=soft_rr,
                                    once_per_day=True,
                                    risk_frac=risk,
                                    margin_cap=0.5,
                                    max_hold=360,
                                    cool=45,
                                ),
                            )
                        )

    hits = []
    for i, (name, kw) in enumerate(cfgs, 1):
        try:
            w30 = sim_orb_add(wins["30d"], **kw)
        except Exception as e:
            continue
        if w30["pnl"] <= 0:
            continue
        outs = {k: sim_orb_add(w, **kw) for k, w in wins.items()}
        g365 = all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d", "365d"))
        g180 = all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d"))
        row = {"name": name, "params": kw, "windows": outs, "g365": g365, "g180": g180}
        if g180 or g365 or (outs["14d"]["pnl"] > 0 and outs["30d"]["pnl"] > 0):
            hits.append(row)
        if i % 20 == 0:
            print(f"... {i}/{len(cfgs)} hits={len(hits)}", flush=True)

    hits.sort(
        key=lambda r: (r["g365"], r["g180"], r["windows"]["365d"]["pnl"], -r["windows"]["365d"]["dd"]),
        reverse=True,
    )
    print(f"\nhits={len(hits)} g365={sum(1 for h in hits if h['g365'])}", flush=True)
    for r in hits[:20]:
        w = r["windows"]
        print(
            f"g365={r['g365']} 14={w['14d']['pnl']:7.1f} 30={w['30d']['pnl']:7.1f} "
            f"60={w['60d']['pnl']:7.1f} 180={w['180d']['pnl']:7.1f} 365={w['365d']['pnl']:7.1f} "
            f"dd={w['365d']['dd']:5.1f}  {r['name']}",
            flush=True,
        )
    OUT.write_text(json.dumps({"hits": hits[:40]}, ensure_ascii=False, indent=2), encoding="utf-8")
    best = next((h for h in hits if h["g365"]), None)
    if best:
        print("BEST", best["name"], best["windows"]["365d"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
