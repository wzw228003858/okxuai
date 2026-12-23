#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1-year backtest: XAU ORB v3 + DNA keep/kick filters (live signal path)."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import make_orb_v3, tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb_dna_1y.json"
REC = ROOT / "runs" / "recommend_xau_orb_dna_1y.json"
base.CT = 0.001

SL, RR = 22.0, 1.2
SK = dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5, equity0=500.0)


def make_orb_dna(
    candles,
    *,
    sl_pts=SL,
    rr=RR,
    min_range=5.0,
    max_range=35.0,
    ban_hour=10,
    ban_brk_lo=1.5,
    ban_brk_hi=3.0,
    side_tf=60,
):
    """ORB v3 + DNA: skip narrow range, ban UTC hour, skip mid breakout chase.

    Day is only marked traded when a signal is actually taken, so skipping a
    bad hour/breakout can still allow a later same-day entry.
    """
    _o, h, l, c = base.prep(candles)
    day_orb = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if 7 <= hr < 8:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))

    bias = tf_bias_map(candles, side_tf)
    traded = set()

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < 8 or hr >= 16:
            return None
        if ban_hour is not None and hr == ban_hour:
            return None
        day = ts // 86400000
        if day not in day_orb:
            return None
        orb_h, orb_l = day_orb[day]
        rng = orb_h - orb_l
        if rng < min_range or rng > max_range:
            return None
        if day in traded:
            return None

        trend = bias.get(ts, "flat")
        entry = float(rows[i + 1][1])

        if c[i] > orb_h and c[i - 1] <= orb_h:
            if trend != "buy":
                return None
            brk = float(c[i]) - orb_h
            if ban_brk_lo <= brk < ban_brk_hi:
                return None
            traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < orb_l and c[i - 1] >= orb_l:
            if trend != "sell":
                return None
            brk = orb_l - float(c[i])
            if ban_brk_lo <= brk < ban_brk_hi:
                return None
            traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def summarize(trades, equity0=500.0):
    if not trades:
        return {"n": 0, "pnl": 0.0, "wr": 0.0, "dd": 0.0, "ret_pct": 0.0, "per_day": 0.0, "why": {}}
    eq = equity0
    peak = eq
    dd = 0.0
    xs = sorted(trades, key=lambda t: t["entry_ts"])
    for t in xs:
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
    n = len(xs)
    wins = sum(1 for t in xs if t["pnl"] > 0)
    pnl = sum(t["pnl"] for t in xs)
    why = dict(Counter(t["why"] for t in xs))
    days = max((xs[-1]["entry_ts"] - xs[0]["entry_ts"]) / 86400000, 1.0)
    return {
        "n": n,
        "pnl": round(pnl, 1),
        "wr": round(wins / n * 100, 1),
        "dd": round(dd, 1),
        "ret_pct": round((eq - equity0) / equity0 * 100, 1),
        "equity1": round(eq, 1),
        "per_day": round(n / max(days, 1), 2),
        "why": why,
        "buy_pnl": round(sum(t["pnl"] for t in xs if t["side"] == "buy"), 1),
        "sell_pnl": round(sum(t["pnl"] for t in xs if t["side"] == "sell"), 1),
    }


def run_window(rows, days, maker_fn):
    nbar = days * 1440
    chunk = rows[-nbar:]
    warm = rows[-min(len(rows), nbar + 5 * 1440) :]
    cut = int(chunk[0][0])
    sig = maker_fn(warm)
    trades = [t for t in sim_trades(warm, sig, **SK) if t["entry_ts"] >= cut]
    return summarize(trades), trades


def seg30(rows, maker_fn, n_segs=12):
    out = []
    for k in range(n_segs):
        hi = k * 30
        lo = (k + 1) * 30
        end_i = len(rows) - hi * 1440
        start_i = len(rows) - lo * 1440
        if start_i < 0:
            break
        chunk = rows[start_i:end_i]
        warm = rows[max(0, start_i - 5 * 1440) : end_i]
        cut = int(chunk[0][0])
        sig = maker_fn(warm)
        trades = [t for t in sim_trades(warm, sig, **SK) if t["entry_ts"] >= cut]
        s = summarize(trades)
        label = f"-{lo}..{-hi if hi else 0}"
        out.append({"seg": label, **s})
    return list(reversed(out))


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"cache days≈{len(rows)/1440:.1f}", flush=True)

    variants = {
        "baseline": lambda c: make_orb_v3(
            c, sl_pts=SL, rr=RR, once_per_day=True, side_tf=60, require_tf=True, min_range=3.0, max_range=35.0
        ),
        "dna_full": lambda c: make_orb_dna(c),  # rng>=5, ban h10, ban brk 1.5-3
        "dna_simple": lambda c: make_orb_dna(c, ban_brk_lo=99, ban_brk_hi=99),  # only rng+hour
    }

    report = {"equity0": 500, "fee": 0.0002, "params": {"sl_pts": SL, "rr": RR, "risk_frac": 0.03}}
    for name, maker in variants.items():
        print(f"\n===== {name} =====", flush=True)
        windows = {}
        for d in (14, 30, 60, 90, 180, 270, 365):
            s, _ = run_window(rows, d, maker)
            windows[f"{d}d"] = s
            print(
                f"  {d:3d}d  pnl={s['pnl']:8.1f} n={s['n']:3d} wr={s['wr']:5.1f}% "
                f"dd={s['dd']:5.1f}% /d={s['per_day']:.2f}",
                flush=True,
            )
        segs = seg30(rows, maker, 12)
        green = sum(1 for x in segs if x["pnl"] > 0)
        print(f"  segs_green={green}/{len(segs)}", flush=True)
        for x in segs:
            mark = "+" if x["pnl"] > 0 else "-"
            print(f"    {mark} {x['seg']}: pnl={x['pnl']:7.1f} n={x['n']:2d} wr={x['wr']:5.1f}%", flush=True)
        report[name] = {
            "windows": windows,
            "segs": segs,
            "segs_green": f"{green}/{len(segs)}",
            "all_green_14_365": all(windows[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d", "365d")),
        }

    base_y = report["baseline"]["windows"]["365d"]
    dna_y = report["dna_full"]["windows"]["365d"]
    simple_y = report["dna_simple"]["windows"]["365d"]
    pick = "dna_full"
    REC.write_text(
        json.dumps(
            {
                "name": "xau_orb_dna_1y",
                "live": False,
                "inst_id": "XAU-USDT-SWAP",
                "equity0": 500,
                "pick": pick,
                "rules": [
                    "伦敦ORB + 1H方向过滤（原策略）",
                    "区间宽度 ≥ 5 点",
                    "禁止 UTC 10 开仓",
                    "突破幅度在 1.5–3.0 点之间跳过（可同日稍后重试）",
                    "sl=22 rr=1.2 risk=3% 一天最多一笔成功开仓",
                ],
                "year": dna_y,
                "vs_baseline": {
                    "baseline_365": base_y,
                    "dna_365": dna_y,
                    "simple_365": simple_y,
                    "delta_pnl": round(dna_y["pnl"] - base_y["pnl"], 1),
                    "delta_dd": round(dna_y["dd"] - base_y["dd"], 1),
                },
                "all_green": report["dna_full"]["all_green_14_365"],
                "segs_green": report["dna_full"]["segs_green"],
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\nRESULT dna_full 365d={dna_y['pnl']} dd={dna_y['dd']} "
        f"vs base {base_y['pnl']}/{base_y['dd']} Δpnl={dna_y['pnl']-base_y['pnl']:+.1f} Δdd={dna_y['dd']-base_y['dd']:+.1f}",
        flush=True,
    )
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
