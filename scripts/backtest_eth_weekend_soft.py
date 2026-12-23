#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETH soft-avg backtest: weekend-only entries, 500U, Maker fee. No live."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import compare_eth_indicators as cmp  # noqa: E402
import search_eth_profit_20 as eng  # noqa: E402
from okxuai.xau_scalp import _ema, size_contracts  # noqa: E402

CACHE = ROOT / "data" / "candles" / "ETH_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_eth_weekend_soft.json"

eng.CT = 0.1
EQ = 500.0
BJ = timezone(timedelta(hours=8))


def is_weekend_bj(ts_ms: int) -> bool:
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=BJ)
    return dt.weekday() >= 5


def run_weekend(
    candles,
    bias,
    *,
    add_pts=10.0,
    tp_pts=5.0,
    sl_pts=20.0,
    max_adds=3,
    max_hold=180,
    cool=1,
    fee=0.0002,
    m1="either",
    soft_tp=3.5,
    equity0=500.0,
    risk_frac=0.03,
    margin_cap_frac=0.15,
    lever=10.0,
):
    """Same as eng.run_v2 but only opens on Beijing Sat/Sun."""
    eq = equity0
    cool_left = 0
    trades = []
    i = 40
    peak = eq
    max_dd = 0.0
    max_open = 1 + max_adds
    weekend_days = max(
        sum(1 for c in candles if is_weekend_bj(int(c[0]))) / 1440.0,
        1e-9,
    )

    while i < len(candles) - 2:
        ts = int(candles[i][0])
        if cool_left > 0:
            cool_left -= 1
            i += 1
            continue
        if not is_weekend_bj(ts):
            i += 1
            continue

        b = bias.get(ts, "flat")
        win = candles[max(0, i - 60) : i + 1]
        closes = [float(c[4]) for c in win]
        if len(closes) < 15 or b not in ("buy", "sell", "both"):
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
                ct_val=eng.CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap_frac,
            )
        )
        lots = [eng.Lot(entry, layer_sz)]
        fees = layer_sz * eng.CT * entry * fee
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
                        fees += lot.sz * eng.CT * px * fee
                        realized += ((px - lot.entry) if side == "buy" else (lot.entry - px)) * eng.CT * lot.sz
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
                            lots.append(eng.Lot(need, layer_sz))
                            fees += layer_sz * eng.CT * need * fee
                        else:
                            break
                    else:
                        need = max(x.entry for x in lots) + add_pts
                        if hi >= need:
                            lots.append(eng.Lot(need, layer_sz))
                            fees += layer_sz * eng.CT * need * fee
                        else:
                            break

            def sl():
                nonlocal lots, fees, realized, exit_why
                if len(lots) < max_open:
                    return False
                a = eng.avg_px(lots)
                if side == "buy":
                    slpx = a - sl_pts
                    if lo <= slpx:
                        fees += sum(x.sz for x in lots) * eng.CT * slpx * fee
                        realized += sum((slpx - x.entry) * eng.CT * x.sz for x in lots)
                        lots, exit_why = [], "sl"
                        return True
                else:
                    slpx = a + sl_pts
                    if hi >= slpx:
                        fees += sum(x.sz for x in lots) * eng.CT * slpx * fee
                        realized += sum((x.entry - slpx) * eng.CT * x.sz for x in lots)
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
            fees += sum(x.sz for x in lots) * eng.CT * cl * fee
            realized += sum(
                ((cl - x.entry) if side == "buy" else (x.entry - cl)) * eng.CT * x.sz for x in lots
            )
            if exit_why not in ("tp_all", "sl"):
                exit_why = "time"

        pnl = realized - fees
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        trades.append({"pnl": pnl, "exit_why": exit_why, "side": side})
        cool_left = cool
        i = max(j, i + 1) + 1

    n = len(trades)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    by_why: dict[str, int] = {}
    for t in trades:
        by_why[t["exit_why"]] = by_why.get(t["exit_why"], 0) + 1
    return {
        "n": n,
        "per_weekend_day": round(n / weekend_days, 2),
        "weekend_days": round(weekend_days, 2),
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(sum(t["pnl"] for t in trades), 2),
        "dd": round(max_dd, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "equity1": round(eq, 2),
        "exit_why": by_why,
    }


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(
        f"ETH bars={len(rows)} days≈{len(rows)/1440:.1f} eq={EQ} weekend_only=1 fee=maker",
        flush=True,
    )

    variants = {
        "soft3.5_h180": dict(
            soft_tp=3.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=180, cool=1, m1="either", fee=0.0002
        ),
        "soft4.5_h150": dict(
            soft_tp=4.5, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either", fee=0.0002
        ),
        "soft4.0_h150": dict(
            soft_tp=4.0, tp_pts=5, add_pts=10, sl_pts=20, max_adds=3, max_hold=150, cool=1, m1="either", fee=0.0002
        ),
    }
    # also all-week baseline on same 60d for comparison
    windows = {f"{d}d": rows[-(d * 1440) :] for d in (14, 30, 60, 90, 180, 365)}

    report = {
        "mode": "backtest_only",
        "equity0": EQ,
        "ctVal": eng.CT,
        "fee": 0.0002,
        "entry_gate": "beijing_sat_sun_only",
        "sizing": {"risk_frac": 0.03, "margin_cap_frac": 0.15, "lever": 10},
        "cache_days": round(len(rows) / 1440, 1),
        "variants": {},
    }

    for name, kw in variants.items():
        print(f"\n=== weekend {name} ===", flush=True)
        outs = {}
        for wk, w in windows.items():
            bias = cmp.bias_none(w)
            r = run_weekend(w, bias, equity0=EQ, risk_frac=0.03, margin_cap_frac=0.15, **kw)
            outs[wk] = r
            print(
                f"  {wk:5s} pnl={r['pnl']:8.1f} ({r['ret_pct']:+6.1f}%) "
                f"/wend_d={r['per_weekend_day']:5.1f} win={r['win']:5.1f}% "
                f"dd={r['dd']:5.1f}% n={r['n']} wdays={r['weekend_days']}",
                flush=True,
            )
        # all-week compare on 60d
        w60 = windows["60d"]
        all_week = eng.run_v2(w60, cmp.bias_none(w60), equity0=EQ, **kw)
        outs["60d_all_week_compare"] = {
            **all_week,
            "ret_pct": round(all_week["pnl"] / EQ * 100, 2),
            "note": "same params but open any day (not weekend-gated)",
        }
        print(
            f"  60d ALL-WEEK compare pnl={all_week['pnl']:.1f} /d={all_week['per_day']:.1f} "
            f"win={all_week['win']:.1f}% dd={all_week['dd']:.1f}%",
            flush=True,
        )
        report["variants"][name] = {"params": kw, "windows": outs}

    best_name = max(variants, key=lambda n: report["variants"][n]["windows"]["365d"]["pnl"])
    best = report["variants"][best_name]
    report["recommend_weekend"] = {
        "name": best_name,
        "params": best["params"],
        "365d": best["windows"]["365d"],
        "60d": best["windows"]["60d"],
        "14d": best["windows"]["14d"],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\nBEST weekend 1y: {best_name} "
        f"pnl={best['windows']['365d']['pnl']}U ({best['windows']['365d']['ret_pct']}%)",
        flush=True,
    )
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
