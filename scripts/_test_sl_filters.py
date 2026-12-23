#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Test pre-entry filters to kick high-SL / dead-cat bounce names."""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
EQ0 = 500.0
LEVER = 5.0
OUT = ROOT / "runs" / "bt_flows" / "sl_filter_tests.json"


def simulate(legs, *, eq0=EQ0, lever=LEVER):
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_sl = n_sess = wins = 0
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            eq = 0.0
            break
    return {
        "end": round(eq, 1),
        "pnl": round(eq - eq0, 1),
        "min": round(min_eq, 1),
        "dd": round(max_dd, 1),
        "n_sess": n_sess,
        "n_legs": len(legs),
        "n_sl": n_sl,
        "sl_rate": round(100 * n_sl / len(legs), 1) if legs else 0,
        "win_sess": round(100 * wins / n_sess, 1) if n_sess else 0,
    }


def enrich(legs):
    """Add pre-trade features and labels."""
    # rolling per-inst SL rate using past legs only
    hist = defaultdict(lambda: {"n": 0, "sl": 0})
    out = []
    for x in sorted(legs, key=lambda z: (z["ts"], z["inst"])):
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        bounce = float(x["h"]) / float(x["o"]) - 1.0 if x["o"] else 0
        h = hist[x["inst"]]
        past_sl_rate = (h["sl"] / h["n"]) if h["n"] >= 3 else None
        past_n = h["n"]
        row = {
            **x,
            "exit": reason,
            "is_sl": reason == "sl",
            "abs_rank": abs(float(x["rank_ret"])),
            "bounce": bounce,
            "past_n": past_n,
            "past_sl_rate": past_sl_rate,
        }
        out.append(row)
        h["n"] += 1
        h["sl"] += int(reason == "sl")
    return out


def apply_filter(rows, name, pred):
    kept = [r for r in rows if pred(r)]
    dropped = [r for r in rows if not pred(r)]
    drop_sl = sum(1 for r in dropped if r["is_sl"])
    drop_ok = sum(1 for r in dropped if not r["is_sl"])
    esp_drop = sum(1 for r in dropped if r["inst"] == "ESP-USDT-SWAP")
    esp_keep_sl = sum(1 for r in kept if r["inst"] == "ESP-USDT-SWAP" and r["is_sl"])
    # strip enrich fields for sim
    legs = [
        {k: r[k] for k in r if k in ("ts", "day", "bj_hour", "inst", "o", "h", "l", "c", "rank_ret", "vol", "dispersion", "side")}
        for r in kept
    ]
    # windows
    days = sorted({x["day"] for x in legs}) if legs else []
    def win(n):
        if not days:
            return simulate([])
        keep = set(days[-n:] if len(days) > n else days)
        return simulate([x for x in legs if x["day"] in keep])

    return {
        "name": name,
        "kept": len(kept),
        "dropped": len(dropped),
        "dropped_sl": drop_sl,
        "dropped_non_sl": drop_ok,
        "precision_drop_sl": round(100 * drop_sl / len(dropped), 1) if dropped else 0,
        "esp_dropped": esp_drop,
        "esp_sl_still_kept": esp_keep_sl,
        "sl_rate_kept": round(100 * sum(1 for r in kept if r["is_sl"]) / len(kept), 1) if kept else 0,
        "1m": win(30),
        "3m": win(90),
        "6m": win(180),
        "12m": win(365),
    }


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    rows = enrich(legs)

    # baseline ATR proxy: (h-l)/o at entry bar only incomplete; use prior abs_rank + vol
    # also compute simple realized vol from panel? keep filters simple/pre-trade

    filters = []
    filters.append(apply_filter(rows, "baseline_no_filter", lambda r: True))

    # 1) blacklist by historical SL rate
    filters.append(
        apply_filter(
            rows,
            "kick_if_past_sl_rate>=40%_n>=3",
            lambda r: not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.40),
        )
    )
    filters.append(
        apply_filter(
            rows,
            "kick_if_past_sl_rate>=50%_n>=4",
            lambda r: not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.50 and r["past_n"] >= 4),
        )
    )

    # 2) higher vol floor
    for vmin in (30e6, 50e6, 80e6, 100e6):
        filters.append(
            apply_filter(rows, f"min_vol>={vmin/1e6:.0f}M", lambda r, v=vmin: r["vol"] >= v)
        )

    # 3) avoid mild dumps that often bounce (keep deeper losers)
    filters.append(
        apply_filter(rows, "abs_rank>=8%", lambda r: r["abs_rank"] >= 0.08)
    )
    filters.append(
        apply_filter(rows, "abs_rank>=10%", lambda r: r["abs_rank"] >= 0.10)
    )

    # 4) avoid extreme names already stretched (often squeeze continuation)
    filters.append(
        apply_filter(rows, "abs_rank<=20%", lambda r: r["abs_rank"] <= 0.20)
    )

    # 5) combo: vol + mild dump kick
    filters.append(
        apply_filter(
            rows,
            "vol>=50M AND abs_rank>=8%",
            lambda r: r["vol"] >= 50e6 and r["abs_rank"] >= 0.08,
        )
    )
    filters.append(
        apply_filter(
            rows,
            "vol>=30M AND (past_sl<40% or n<3)",
            lambda r: r["vol"] >= 30e6
            and not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.40),
        )
    )

    # 6) hard blacklist ESP-like names that dominate SL (data-driven top offenders with high rate)
    # compute final rates
    inst_stats = defaultdict(lambda: {"n": 0, "sl": 0})
    for r in rows:
        inst_stats[r["inst"]]["n"] += 1
        inst_stats[r["inst"]]["sl"] += int(r["is_sl"])
    bad = {
        inst
        for inst, s in inst_stats.items()
        if s["n"] >= 8 and s["sl"] / s["n"] >= 0.35
    }
    filters.append(
        apply_filter(rows, f"blacklist_slrate>=35%_n>=8 ({len(bad)} names)", lambda r: r["inst"] not in bad)
    )

    # print
    print(
        f"{'filter':45s} {'keep':>5} {'drop':>5} {'dSL':>4} {'dOK':>4} {'prec':>5} "
        f"{'sl%':>5} {'1m':>8} {'3m':>10} {'6m':>10} {'12m':>8} espDrop espSLkeep",
        flush=True,
    )
    for f in filters:
        print(
            f"{f['name'][:45]:45s} {f['kept']:5d} {f['dropped']:5d} {f['dropped_sl']:4d} "
            f"{f['dropped_non_sl']:4d} {f['precision_drop_sl']:5.1f} {f['sl_rate_kept']:5.1f} "
            f"{f['1m']['end']:8.1f} {f['3m']['end']:10.1f} {f['6m']['end']:10.1f} {f['12m']['end']:8.1f} "
            f"{f['esp_dropped']:7d} {f['esp_sl_still_kept']:9d}",
            flush=True,
        )

    # show bad names
    print("\nHigh-SL names (n>=8, sl_rate>=35%):", flush=True)
    for inst, s in sorted(inst_stats.items(), key=lambda kv: -kv[1]["sl"] / kv[1]["n"]):
        if s["n"] >= 8 and s["sl"] / s["n"] >= 0.35:
            print(f"  {inst:20s} n={s['n']:3d} sl={s['sl']:3d} rate={100*s['sl']/s['n']:.1f}%", flush=True)

    OUT.write_text(
        json.dumps({"filters": filters, "bad_names": sorted(bad)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
