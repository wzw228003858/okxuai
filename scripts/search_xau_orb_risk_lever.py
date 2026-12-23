#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DNA ORB × risk/lever/margin — unit-trade capture then fast equity replay."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from backtest_xau_orb_dna_1y import make_orb_dna  # noqa: E402
from fix_xau_orb_v3 import make_orb_v3, tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from analyze_xau_orb_trade_dna import build_context  # noqa: E402
from okxuai.xau_scalp import size_contracts  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb_risk_lever.json"
REC = ROOT / "runs" / "recommend_xau_orb_risk_lever.json"
base.CT = 0.001
CT = 0.001
FEE = 0.0002
EQ = 500.0
SL, RR = 22.0, 1.2


def make_wide_dna(candles):
    _o, _h, _l, c = base.prep(candles)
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
    ctx = build_context(candles)
    bias15 = tf_bias_map(candles, 15)
    day_count = defaultdict(int)

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < 8 or hr >= 16:
            return None
        day = ts // 86400000
        orb = day_orb.get(day)
        if not orb:
            return None
        orb_h, orb_l = orb
        rng = orb_h - orb_l
        if not (8 <= rng < 18):
            return None
        if day_count[day] >= 4:
            return None
        if c[i] > orb_h and c[i - 1] <= orb_h:
            side, brk = "buy", float(c[i]) - orb_h
        elif c[i] < orb_l and c[i - 1] >= orb_l:
            side, brk = "sell", orb_l - float(c[i])
        else:
            return None
        if 1.5 <= brk < 3.0:
            return None
        if ctx["bias60"].get(ts, "flat") != side or bias15.get(ts, "flat") != side:
            return None
        entry = float(rows[i + 1][1])
        day_count[day] += 1
        if side == "buy":
            return ("buy", entry, entry - SL, entry + SL * RR, None)
        return ("sell", entry, entry + SL, entry - SL * RR, None)

    return signal_fn


def capture_unit_trades(rows, days, maker, cool=45):
    """Sim with sz forced via risk that yields ~1 contract; store per-contract pnl factors."""
    nbar = days * 1440
    chunk = rows[-nbar:]
    warm = rows[-min(len(rows), nbar + 5 * 1440) :]
    cut = int(float(chunk[0][0]))
    # use tiny risk so path almost doesn't matter for signal timing; cool fixed
    # Actually signal is independent of size — use risk=0.03 lever=10 as timing reference
    sk = dict(max_hold=360, cool=cool, risk_frac=0.03, margin_cap=0.5, lever=10.0, equity0=EQ)
    sig = maker(warm)
    raw = [t for t in sim_trades(warm, sig, **sk) if t["entry_ts"] >= cut]
    units = []
    for t in raw:
        # pnl for 1 contract
        side, entry, exit_px = t["side"], t["entry"], t["exit"]
        raw_pnl = ((exit_px - entry) if side == "buy" else (entry - exit_px)) * CT
        fee = CT * entry * FEE + CT * exit_px * FEE
        units.append(
            {
                "entry_ts": t["entry_ts"],
                "side": side,
                "entry": entry,
                "exit": exit_px,
                "sl_pts": SL,
                "unit_pnl": raw_pnl - fee,  # PnL per 1 contract
                "why": t["why"],
            }
        )
    return units


def replay(units, *, risk_frac, lever, margin_cap, equity0=EQ):
    eq = equity0
    peak = eq
    dd = 0.0
    pnls = []
    for u in units:
        if eq < 50:
            break
        sz = float(
            size_contracts(
                equity=max(eq, 50),
                last=u["entry"],
                sl_pts=u["sl_pts"],
                risk_frac=risk_frac,
                lever=lever,
                ct_val=CT,
                min_sz=1.0,
                margin_cap_frac=margin_cap,
            )
        )
        pnl = u["unit_pnl"] * sz
        eq += pnl
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
        pnls.append(pnl)
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pnl": 0.0, "wr": 0.0, "dd": 0.0, "ret_pct": 0.0, "calmar": 0.0, "avg": 0.0}
    tot = sum(pnls)
    wins = sum(1 for p in pnls if p > 0)
    ret = (eq - equity0) / equity0 * 100
    calmar = (ret / dd) if dd > 1e-6 else (ret if ret > 0 else 0.0)
    return {
        "n": n,
        "pnl": round(tot, 1),
        "wr": round(wins / n * 100, 1),
        "dd": round(dd, 1),
        "ret_pct": round(ret, 1),
        "calmar": round(calmar, 2),
        "avg": round(tot / n, 2),
        "equity1": round(eq, 1),
    }


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"days≈{len(rows)/1440:.1f}", flush=True)

    makers = {
        "dna_once": lambda c: make_orb_dna(c),
        "wide_dna": make_wide_dna,
        "baseline_v3": lambda c: make_orb_v3(
            c, sl_pts=SL, rr=RR, once_per_day=True, side_tf=60, require_tf=True, min_range=3, max_range=35
        ),
    }

    # capture unit trades once per signal × cool × window
    cools = [30, 45]
    day_list = [14, 30, 60, 180, 365]
    cache_u = {}
    for sig, maker in makers.items():
        for cool in cools:
            for d in day_list:
                key = (sig, cool, d)
                print(f"capture {sig} cool={cool} {d}d ...", flush=True)
                cache_u[key] = capture_unit_trades(rows, d, maker, cool=cool)
                print(f"  n={len(cache_u[key])}", flush=True)

    risks = [0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.06, 0.08]
    levers = [3.0, 5.0, 8.0, 10.0, 12.0, 15.0, 20.0]
    caps = [0.2, 0.3, 0.4, 0.5, 0.65, 0.8]

    hits = []
    total = len(makers) * len(cools) * len(risks) * len(levers) * len(caps)
    i = 0
    for sig in makers:
        for cool in cools:
            u365 = cache_u[(sig, cool, 365)]
            if len(u365) < 40:
                continue
            for risk in risks:
                for lever in levers:
                    for cap in caps:
                        i += 1
                        y = replay(u365, risk_frac=risk, lever=lever, margin_cap=cap)
                        if y["pnl"] <= 0 or y["dd"] > 55:
                            continue
                        wins = {
                            f"{d}d": replay(cache_u[(sig, cool, d)], risk_frac=risk, lever=lever, margin_cap=cap)
                            for d in day_list
                        }
                        g = all(wins[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "180d", "365d"))
                        # binding: which constraint bites at eq=500, px~4000
                        sz_risk = (EQ * risk) / (SL * CT)
                        sz_mgn = (EQ * cap * lever) / (4000 * CT)
                        binding = "risk" if sz_risk <= sz_mgn else "margin_x_lever"
                        hits.append(
                            {
                                "sig": sig,
                                "cool": cool,
                                "risk_frac": risk,
                                "lever": lever,
                                "margin_cap": cap,
                                "binding_at_500": binding,
                                "windows": wins,
                                "g": g,
                                "score": round(
                                    wins["365d"]["calmar"] * 40
                                    + wins["365d"]["pnl"] * 0.1
                                    - wins["365d"]["dd"] * 6
                                    + (100 if g else 0)
                                    + (30 if wins["365d"]["dd"] <= 20 else 0),
                                    2,
                                ),
                            }
                        )
            print(f"done {sig} cool={cool} hits={len(hits)} ({i}/{total})", flush=True)

    hits.sort(
        key=lambda r: (r["g"], r["windows"]["365d"]["calmar"], r["windows"]["365d"]["pnl"], -r["windows"]["365d"]["dd"]),
        reverse=True,
    )

    print("\n=== TOP ===", flush=True)
    for r in hits[:25]:
        y = r["windows"]["365d"]
        print(
            f"g={r['g']} {r['sig']} cool={r['cool']} r={r['risk_frac']} L={r['lever']} m={r['margin_cap']} "
            f"bind={r['binding_at_500']} 365={y['pnl']:8.1f} dd={y['dd']:5.1f} cal={y['calmar']:5.2f} "
            f"n={y['n']} score={r['score']}",
            flush=True,
        )

    green = [r for r in hits if r["g"]] or hits
    pick_calmar = max(green, key=lambda r: (r["windows"]["365d"]["calmar"], r["windows"]["365d"]["pnl"]))
    pick_pnl = max(green, key=lambda r: (r["windows"]["365d"]["pnl"], -r["windows"]["365d"]["dd"]))
    pick_safe = min(
        [r for r in green if r["windows"]["365d"]["pnl"] >= 250] or green,
        key=lambda r: (r["windows"]["365d"]["dd"], -r["windows"]["365d"]["calmar"]),
    )
    # balanced: green, dd<=25, max pnl
    bal_pool = [r for r in green if r["windows"]["365d"]["dd"] <= 25]
    pick_bal = max(bal_pool or green, key=lambda r: (r["windows"]["365d"]["pnl"], r["windows"]["365d"]["calmar"]))

    def pack(p, label):
        return {
            "label": label,
            "signal": p["sig"],
            "cool": p["cool"],
            "risk_frac": p["risk_frac"],
            "lever": p["lever"],
            "margin_cap": p["margin_cap"],
            "binding_at_500": p["binding_at_500"],
            "sl_pts": SL,
            "rr": RR,
            "windows": p["windows"],
            "g14_365": p["g"],
            "score": p["score"],
        }

    report = {
        "equity0": EQ,
        "method": "unit_trade_capture + compound replay (signal path from risk=3%/L10 reference)",
        "n_hits": len(hits),
        "top": hits[:40],
        "pick_calmar": pack(pick_calmar, "best_calmar"),
        "pick_pnl": pack(pick_pnl, "max_pnl"),
        "pick_safe": pack(pick_safe, "low_dd"),
        "pick_balanced": pack(pick_bal, "balanced_dd25"),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "name": "xau_orb_risk_lever",
                "live": False,
                "inst_id": "XAU-USDT-SWAP",
                "equity0": EQ,
                "recommend": pack(pick_bal, "balanced"),
                "alt_calmar": pack(pick_calmar, "calmar"),
                "alt_max_pnl": pack(pick_pnl, "max_pnl"),
                "alt_safe": pack(pick_safe, "safe"),
                "signal_notes": {
                    "dna_once": "区间≥5 + 禁UTC10 + 跳过突破1.5-3 + 一天一笔（可同日重试）",
                    "wide_dna": "顺1H+15m + 区间8-18 + 跳过1.5-3突破，一天最多4笔",
                    "baseline_v3": "原版1H过滤 ORB",
                },
                "sizing": "张数=min(权益×risk/止损点/ctVal, 权益×margin_cap×lever/价格/ctVal)",
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\nBALANCED", pack(pick_bal, "bal"), flush=True)
    print("CALMAR", pack(pick_calmar, "cal")["windows"]["365d"], pack(pick_calmar, "cal"), flush=True)
    print("MAXPNL", pack(pick_pnl, "pnl")["windows"]["365d"], flush=True)
    print("SAFE", pack(pick_safe, "safe")["windows"]["365d"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
