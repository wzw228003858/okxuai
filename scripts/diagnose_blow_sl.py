#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Why did 1y blow? MAE vs EOD; retest top3 with stop-loss. Backtest only."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import mine_pnl_boost_keys as boost  # noqa: E402
import retest_pnl_boost_clean as rt  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "diagnose_blow_sl.json"
REC = ROOT / "runs" / "recommend_top3_with_sl.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 2.0
FEE = 0.0005
MIN_DAY = 5_000_000.0

TOP3 = [
    (
        "H_top3_disp5_abs30_allowUp",
        {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.05,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        3,
        "calendar",
    ),
    (
        "D_top3_abs30_allowUp",
        {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        3,
        "calendar",
    ),
    (
        "F_both_hours_abs30_allowUp",
        {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": [0, 1],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        3,
        "calendar",
    ),
]


def load_panel():
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    uni = json.loads(prev.read_text(encoding="utf-8")).get("universe") or []
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= 3000:
            panel[inst] = rows
    return panel


def apply_sl_ret(o: float, h: float, l: float, c: float, side: str, sl: float | None) -> tuple[float, str]:
    """Return (price_ret, exit_reason). sl is adverse fraction e.g. 0.05."""
    if side == "buy":
        mae = (o - l) / o  # adverse
        mfe = (h - o) / o
        eod = (c - o) / o
        if sl is not None and l <= o * (1 - sl):
            return -sl, "sl"
        return eod, "eod"
    else:
        mae = (h - o) / o
        mfe = (o - l) / o
        eod = (o - c) / o
        if sl is not None and h >= o * (1 + sl):
            return -sl, "sl"
        return eod, "eod"


def leg_metrics(o, h, l, c, side):
    if side == "buy":
        mae = max(0.0, (o - l) / o)
        mfe = max(0.0, (h - o) / o)
        eod = (c - o) / o
    else:
        mae = max(0.0, (h - o) / o)
        mfe = max(0.0, (o - l) / o)
        eod = (o - c) / o
    # hold "too long" signal: was profitable mid-path (mfe) but EOD bad, and MAE not the full story
    # volatility signal: MAE large
    return {"mae": mae, "mfe": mfe, "eod": eod}


def crush_legs_from_snaps(snaps, bj_hour, top_n):
    rows = []
    for s in snaps:
        items = sorted(s.rets.items(), key=lambda x: x[1], reverse=True)
        if len(items) < 8:
            continue
        losers = [i for i, _ in reversed(items)]
        pool = losers[:top_n]
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        btc = s.rets.get("BTC-USDT-SWAP")
        eth = s.rets.get("ETH-USDT-SWAP")
        disp = max(s.rets.values()) - min(s.rets.values())
        for inst in pool:
            if inst not in s.px:
                continue
            o, h, l, c = s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst]
            m = leg_metrics(o, h, l, c, "sell")
            rows.append(
                {
                    "ts": s.ts,
                    "day": dt.strftime("%Y-%m-%d"),
                    "bj_hour": bj_hour,
                    "weekday": dt.weekday(),
                    "kind": "crush_short_lose",
                    "top_n": top_n,
                    "inst": inst,
                    "side": "sell",
                    "rank_ret": s.rets[inst],
                    "abs_rank_ret": abs(s.rets[inst]),
                    "vol": s.vols.get(inst, 0.0),
                    "btc_ret": btc,
                    "eth_ret": eth,
                    "dispersion": disp,
                    "breadth": 0.0,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "mae": m["mae"],
                    "mfe": m["mfe"],
                    "eod_ret": m["eod"],
                    "is_meme": inst.split("-")[0] in {"PEPE", "BONK", "DOGE", "SHIB", "PENGU", "PUMP", "HMSTR"},
                    "is_major": inst.split("-")[0] in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                }
            )
    return rows


def pass_gate(x, gates):
    return boost.pass_gate_ext(x, gates)


def day_pnls(legs, gates, top_n, lever, sl, mode="calendar"):
    xs = [x for x in legs if x["top_n"] == top_n and pass_gate(x, gates)]
    by_sess = defaultdict(list)
    for x in xs:
        by_sess[x["ts"]].append(x)

    sess_rows = []
    for ts in sorted(by_sess):
        grp = by_sess[ts]
        margin = EQ0 / max(len(grp), 1)
        pnl = 0.0
        n_sl = 0
        mae_max = 0.0
        eod_sum = 0.0
        for x in grp:
            ret, reason = apply_sl_ret(x["o"], x["h"], x["l"], x["c"], x["side"], sl)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
            mae_max = max(mae_max, x["mae"])
            eod_sum += x["eod_ret"]
        dt = datetime.fromtimestamp(ts / 1000, tz=BJ)
        sess_rows.append(
            {
                "ts": ts,
                "day": dt.strftime("%Y-%m-%d"),
                "day_pnl": pnl,
                "weekday": dt.weekday(),
                "n_legs": len(grp),
                "n_sl": n_sl,
                "mae_max": mae_max,
                "avg_eod": eod_sum / len(grp),
            }
        )

    if mode == "session":
        return sess_rows

    by_day = defaultdict(list)
    for r in sess_rows:
        by_day[r["day"]].append(r)
    out = []
    for day in sorted(by_day):
        xs = by_day[day]
        out.append(
            {
                "ts": max(x["ts"] for x in xs),
                "day": day,
                "day_pnl": sum(x["day_pnl"] for x in xs),
                "weekday": xs[0]["weekday"],
                "n_legs": sum(x["n_legs"] for x in xs),
                "n_sessions": len(xs),
                "n_sl": sum(x["n_sl"] for x in xs),
                "mae_max": max(x["mae_max"] for x in xs),
                "avg_eod": sum(x["avg_eod"] for x in xs) / len(xs),
            }
        )
    return out


def run_path(days):
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    min_eq = eq
    blew = False
    blew_day = None
    for d in days:
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        if eq <= 0:
            blew = True
            blew_day = d["day"]
            min_eq = min(min_eq, eq)
            eq = 0.0
            break
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        min_eq = min(min_eq, eq)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "equity1": round(eq, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "peak": round(peak, 2),
    }


def window(days, n):
    return days[-n:] if len(days) > n else days


def diagnose_no_sl(days_no_sl):
    """Classify losing days: spike MAE vs hold-to-EOD decay."""
    losses = [d for d in days_no_sl if d["day_pnl"] < 0]
    if not losses:
        return {}
    # vol_spike: MAE >= 8% (big adverse wick against short)
    # hold_decay: MAE < 5% but EOD still bad (grind against us to next board)
    # mixed: else
    spike = hold = mixed = 0
    spike_pnl = hold_pnl = mixed_pnl = 0.0
    worst = sorted(losses, key=lambda z: z["day_pnl"])[:15]
    for d in losses:
        mae = d.get("mae_max", 0)
        eod = d.get("avg_eod", 0)
        if mae >= 0.08:
            spike += 1
            spike_pnl += d["day_pnl"]
        elif mae < 0.05 and eod < -0.02:
            hold += 1
            hold_pnl += d["day_pnl"]
        else:
            mixed += 1
            mixed_pnl += d["day_pnl"]
    # around blow window Sep-Oct 2025
    blow_win = [d for d in days_no_sl if "2025-09-01" <= d["day"] <= "2025-10-15"]
    return {
        "n_loss_days": len(losses),
        "class": {
            "vol_spike_mae_ge8pct": {"n": spike, "pnl_sum": round(spike_pnl, 1)},
            "hold_decay_mae_lt5_eod_bad": {"n": hold, "pnl_sum": round(hold_pnl, 1)},
            "mixed": {"n": mixed, "pnl_sum": round(mixed_pnl, 1)},
        },
        "worst15": [
            {
                "day": d["day"],
                "pnl": round(d["day_pnl"], 1),
                "mae_max": round(d["mae_max"] * 100, 1),
                "avg_eod": round(d["avg_eod"] * 100, 1),
                "tag": (
                    "VOL_SPIKE"
                    if d["mae_max"] >= 0.08
                    else ("HOLD_DECAY" if d["mae_max"] < 0.05 and d["avg_eod"] < -0.02 else "MIXED")
                ),
            }
            for d in worst
        ],
        "blow_window_2025_09_10": {
            "n": len(blow_win),
            "pnl": round(sum(d["day_pnl"] for d in blow_win), 1),
            "avg_mae": round(sum(d["mae_max"] for d in blow_win) / len(blow_win) * 100, 2) if blow_win else 0,
            "loss_days": [
                {
                    "day": d["day"],
                    "pnl": round(d["day_pnl"], 1),
                    "mae_max_pct": round(d["mae_max"] * 100, 1),
                    "eod_pct": round(d["avg_eod"] * 100, 1),
                }
                for d in blow_win
                if d["day_pnl"] < 0
            ][:20],
        },
    }


def main() -> int:
    panel = load_panel()
    # build crush legs with OHLC path for top_n 3
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=MIN_DAY)
        legs.extend(crush_legs_from_snaps(snaps, h, top_n=3))
        # also top5 for baseline compare
        legs.extend(crush_legs_from_snaps(snaps, h, top_n=5))
    print(f"panel={len(panel)} crush_legs={len(legs)}", flush=True)

    # diagnose on H recipe no SL
    name0, g0, t0, mode0 = TOP3[0]
    days0 = day_pnls(legs, g0, t0, LEVER, sl=None, mode=mode0)
    diag = diagnose_no_sl(days0)
    print("\n=== BLOW DIAGNOSIS (H, no SL) ===", flush=True)
    print(json.dumps(diag.get("class"), ensure_ascii=False, indent=2), flush=True)
    print("worst15:", flush=True)
    for w in diag.get("worst15", []):
        print(f"  {w['day']} pnl={w['pnl']:8.1f} MAE={w['mae_max']:5.1f}% EOD={w['avg_eod']:6.1f}% {w['tag']}", flush=True)
    bw = diag.get("blow_window_2025_09_10", {})
    print(f"\nSep-Oct2025 window pnl={bw.get('pnl')} avg_mae={bw.get('avg_mae')}%", flush=True)
    for d in bw.get("loss_days", [])[:12]:
        print(f"  {d['day']} pnl={d['pnl']:8.1f} MAE={d['mae_max_pct']:5.1f}% EOD={d['eod_pct']:6.1f}%", flush=True)

    sl_grid = [None, 0.03, 0.05, 0.08, 0.10, 0.12]
    results = []
    print(
        f"\n{'name':28s} {'sl':>5} {'180pnl':>8} {'180dd':>6} {'365pnl':>8} {'365dd':>6} "
        f"{'min':>7} blew  blew@       sl_hits",
        flush=True,
    )
    for name, gates, top_n, mode in TOP3:
        for sl in sl_grid:
            days = day_pnls(legs, gates, top_n, LEVER, sl=sl, mode=mode)
            w180 = run_path(window(days, 180))
            w365 = run_path(window(days, 365))
            sl_hits = sum(d.get("n_sl", 0) for d in days)
            row = {
                "name": name,
                "sl": sl,
                "180d": w180,
                "365d": w365,
                "sl_hits": sl_hits,
                "n_days": len(days),
                "gates": gates,
                "top_n": top_n,
            }
            results.append(row)
            sls = "none" if sl is None else f"{sl*100:.0f}%"
            print(
                f"{name[:28]:28s} {sls:>5} {w180['pnl']:8.1f} {w180['dd']:6.2f} "
                f"{w365['pnl']:8.1f} {w365['dd']:6.2f} {w365['min_eq']:7.1f} "
                f"{str(w365['blew']):5s} {str(w365.get('blew_day') or '-'):12s} {sl_hits:5d}",
                flush=True,
            )

    # pick best SL per recipe: survive 365, max 180 pnl; else max 365 pnl among survivors
    picks = []
    for name, gates, top_n, mode in TOP3:
        cand = [r for r in results if r["name"] == name]
        survive = [r for r in cand if not r["365d"]["blew"]]
        if survive:
            survive.sort(key=lambda z: (-z["365d"]["pnl"], z["365d"]["dd"], -z["180d"]["pnl"]))
            best = survive[0]
        else:
            # least bad: latest blow / highest min_eq on 365
            cand.sort(key=lambda z: (z["365d"]["blew"], -z["365d"]["min_eq"], -z["180d"]["pnl"]))
            best = cand[0]
        picks.append(best)

    report = {
        "live": False,
        "lever": LEVER,
        "equity0": EQ0,
        "diagnosis_H_no_sl": diag,
        "verdict": (
            "Primary blow driver = intra-day adverse spikes (MAE) against shorts; "
            "hold-to-next-board secondary. SL clips spikes."
            if (diag.get("class") or {}).get("vol_spike_mae_ge8pct", {}).get("n", 0)
            >= (diag.get("class") or {}).get("hold_decay_mae_lt5_eod_bad", {}).get("n", 0)
            else "Hold-to-EOD decay dominates; shorter hold / earlier exit may matter more than tight SL."
        ),
        "sl_grid_results": results,
        "best_sl_per_recipe": picks,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "verdict": report["verdict"],
                "diagnosis_class": diag.get("class"),
                "top3_with_sl": [
                    {
                        "name": p["name"],
                        "sl": p["sl"],
                        "180d": p["180d"],
                        "365d": p["365d"],
                        "gates": p["gates"],
                        "top_n": p["top_n"],
                    }
                    for p in picks
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n=== BEST SL PER RECIPE ===", flush=True)
    for p in picks:
        print(
            f"  {p['name']} sl={p['sl']} 180={p['180d']['pnl']:.1f}/{p['180d']['dd']:.1f} "
            f"365={p['365d']['pnl']:.1f}/{p['365d']['dd']:.1f} blew={p['365d']['blew']}",
            flush=True,
        )
    print(f"verdict: {report['verdict']}", flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
