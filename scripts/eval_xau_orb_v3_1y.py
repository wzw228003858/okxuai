#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-evaluate XAU ORB v3 (1H filter) on full ~1y local cache."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import make_orb_v3  # noqa: E402
from fix_xau_orb import eval_all  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from search_xau_orb import make_orb_fast  # noqa: E402
import search_xau_native as base  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_xau_orb_v3_1y.json"
REC = ROOT / "runs" / "recommend_xau_native.json"
base.CT = 0.001


def window_slice(rows, days):
    n = min(len(rows), int(days * 1440))
    return rows[-n:]


def isolated_segs(rows, maker, seg_days=30, **sk):
    """Non-overlapping segments from end: -30..0, -60..-30, ... covering available data."""
    out = {}
    max_days = int(len(rows) / 1440)
    n_segs = max_days // seg_days
    for s in range(n_segs):
        lo = s * seg_days
        hi = (s + 1) * seg_days
        end_i = len(rows) - lo * 1440
        start_i = len(rows) - hi * 1440
        if start_i < 0:
            break
        warm = rows[max(0, start_i - 2 * 1440) : end_i]
        chunk_start = int(rows[start_i][0])
        trades = [t for t in sim_trades(warm, maker(warm), **sk) if t["entry_ts"] >= chunk_start]
        px0, px1 = float(rows[start_i][4]), float(rows[end_i - 1][4])
        key = f"-{hi}..-{lo}"
        out[key] = {
            "n": len(trades),
            "pnl": round(sum(t["pnl"] for t in trades), 2),
            "buy_pnl": round(sum(t["pnl"] for t in trades if t["side"] == "buy"), 2),
            "sell_pnl": round(sum(t["pnl"] for t in trades if t["side"] == "sell"), 2),
            "gold_ret_pct": round((px1 / px0 - 1) * 100, 2),
        }
    return out


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    days_avail = len(rows) / 1440.0
    print(f"cache bars={len(rows)} days≈{days_avail:.1f}", flush=True)

    win_days = [14, 30, 60, 90, 120, 180, 270, 365]
    win_days = [d for d in win_days if d * 1440 <= len(rows) + 1440]  # allow near-full
    # always include full available as "all"
    windows = {f"{d}d": window_slice(rows, d) for d in win_days}
    windows["all"] = rows
    for k, w in windows.items():
        print(f"  window {k}: bars={len(w)} days≈{len(w)/1440:.1f}", flush=True)

    variants = [
        ("v3_1h_rr18", dict(sl_pts=22, rr=1.8, side_tf=60, require_tf=True), dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5)),
        ("v3_1h_rr22", dict(sl_pts=22, rr=2.2, side_tf=60, require_tf=True), dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5)),
        ("v3_1h_rr12", dict(sl_pts=22, rr=1.2, side_tf=60, require_tf=True), dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5)),
        ("v3_1h_rr18_r012", dict(sl_pts=22, rr=1.8, side_tf=60, require_tf=True), dict(max_hold=360, cool=45, risk_frac=0.012, margin_cap=0.2)),
        ("old_no_filter", None, dict(max_hold=360, cool=45, risk_frac=0.03, margin_cap=0.5)),
    ]

    results = []
    for name, kw, sk in variants:
        if kw is None:
            maker = lambda r: make_orb_fast(r, sl_pts=22, rr=1.8, trade_end=16, once_per_day=True)
        else:
            maker = lambda r, kw=kw: make_orb_v3(r, trade_end=16, once_per_day=True, **kw)

        print(f"\n=== {name} ===", flush=True)
        outs = {}
        for k, w in windows.items():
            trades = sim_trades(w, maker(w), **sk)
            n = len(trades)
            pnl = sum(t["pnl"] for t in trades)
            wins = sum(1 for t in trades if t["pnl"] > 0)
            buys = [t for t in trades if t["side"] == "buy"]
            sells = [t for t in trades if t["side"] == "sell"]
            why = {}
            for t in trades:
                why[t["why"]] = why.get(t["why"], 0) + 1
            eq = 500.0
            peak = 500.0
            dd = 0.0
            for t in trades:
                eq += t["pnl"]
                peak = max(peak, eq)
                dd = max(dd, (peak - eq) / peak * 100 if peak else 0)
            days = max(len(w) / 1440.0, 1e-9)
            outs[k] = {
                "n": n,
                "per_day": round(n / days, 2),
                "win": round(wins / n * 100, 2) if n else 0,
                "pnl": round(pnl, 2),
                "dd": round(dd, 2),
                "ret_pct": round((eq - 500) / 500 * 100, 2),
                "equity1": round(eq, 2),
                "buy_pnl": round(sum(t["pnl"] for t in buys), 2),
                "sell_pnl": round(sum(t["pnl"] for t in sells), 2),
                "why": why,
            }
            print(
                f"  {k:5s} pnl={outs[k]['pnl']:8.1f} n={n:4d} wr={outs[k]['win']:5.1f}% "
                f"dd={outs[k]['dd']:5.1f}% buy/sell={outs[k]['buy_pnl']:.0f}/{outs[k]['sell_pnl']:.0f} "
                f"time%={why.get('time',0)/max(n,1)*100:.0f}",
                flush=True,
            )

        segs = isolated_segs(rows, maker, 30, **sk)
        green_segs = sum(1 for v in segs.values() if v["pnl"] > 0)
        print(f"  30d-segs green {green_segs}/{len(segs)}", flush=True)
        for k, v in segs.items():
            mark = "+" if v["pnl"] > 0 else "-"
            print(
                f"    {mark} {k}: pnl={v['pnl']:7.1f} n={v['n']:3d} "
                f"gold={v['gold_ret_pct']:+.1f}% buy/sell={v['buy_pnl']:.0f}/{v['sell_pnl']:.0f}",
                flush=True,
            )

        year_key = "365d" if "365d" in outs else "all"
        row = {
            "name": name,
            "kw": kw,
            "sim_kw": sk,
            "windows": outs,
            "segs30": segs,
            "segs_green": green_segs,
            "segs_total": len(segs),
            "year_pnl": outs[year_key]["pnl"],
            "year_dd": outs[year_key]["dd"],
            "all_green_to_90": all(outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "90d") if k in outs),
            "all_green_to_365": all(
                outs[k]["pnl"] > 0 for k in ("14d", "30d", "60d", "90d", "180d", "365d") if k in outs
            ),
        }
        results.append(row)

    # pick best: prefer all_green_to_365, then year pnl, then segs_green
    ranked = sorted(
        results,
        key=lambda x: (
            x["all_green_to_365"],
            x["all_green_to_90"],
            x["segs_green"] / max(x["segs_total"], 1),
            x["year_pnl"],
        ),
        reverse=True,
    )
    best = ranked[0]
    print("\n=== RANKED ===", flush=True)
    for r in ranked:
        print(
            f"{r['name']:20s} year={r['year_pnl']:8.1f} dd={r['year_dd']:5.1f} "
            f"segs={r['segs_green']}/{r['segs_total']} "
            f"g90={r['all_green_to_90']} g365={r['all_green_to_365']}",
            flush=True,
        )

    report = {
        "cache_days": round(days_avail, 1),
        "equity0": 500,
        "ranked": [
            {
                "name": r["name"],
                "kw": r["kw"],
                "sim_kw": r["sim_kw"],
                "year_pnl": r["year_pnl"],
                "year_dd": r["year_dd"],
                "segs_green": r["segs_green"],
                "segs_total": r["segs_total"],
                "all_green_to_90": r["all_green_to_90"],
                "all_green_to_365": r["all_green_to_365"],
                "windows": r["windows"],
                "segs30": r["segs30"],
            }
            for r in ranked
        ],
        "recommend": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    w = best["windows"]
    rec = {
        "name": "xau_london_orb_v3_1h_1y",
        "inst_id": "XAU-USDT-SWAP",
        "equity0": 500.0,
        "live": False,
        "strategy": "london_orb_1h_filter",
        "cache_days": round(days_avail, 1),
        "params": {
            **(best["kw"] or {}),
            **best["sim_kw"],
            "trade_end_utc": 16,
            "once_per_day": True,
            "orb_utc": [7, 8],
            "lever": 10,
            "fee": 0.0002,
            "ctVal": 0.001,
        },
        "backtest": {k: w[k] for k in w if k != "all"},
        "backtest_full": w.get("all") or w.get("365d"),
        "segments_30d": best["segs30"],
        "segs_green": f"{best['segs_green']}/{best['segs_total']}",
        "all_green_to_365": best["all_green_to_365"],
        "note": "Revalidated on ~420d local 1m cache; 1H EMA side filter.",
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nRECOMMEND", best["name"], "year", best["year_pnl"], "segs", f"{best['segs_green']}/{best['segs_total']}", flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
