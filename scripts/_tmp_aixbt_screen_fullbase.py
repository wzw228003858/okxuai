# -*- coding: utf-8 -*-
"""Rescreen aixbt first5 variants: noblock = full baseline keep_trades pnl."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
OUT = FLOW / "F_probe_bj01_aixbt_first5_fullbase.json"

VARIANTS = {
    "base_peak06": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15),
    "peak08": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.008, h60_min=0.035, d1_lo=5, d1_hi=15),
}


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = tuple(float(x) for x in r[1:5])
            except Exception:
                pass
        href += HOUR
    return by


def walk(by, entry, em, exit_ms):
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    dump1 = dump5 = None
    max60 = 0.0
    reclaim_before_d5 = False
    bars = []
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        _o, _h, l, c = got
        hold = (tt - t0) // MIN + 1
        fav = (entry - l) / entry
        adv = (c - entry) / entry
        peak_fav = max(peak_fav, fav)
        if dump1 is not None and dump5 is None and c <= entry + 1e-15:
            reclaim_before_d5 = True
        if dump1 is None and adv >= 0.01 - 1e-15:
            dump1 = hold
        if dump5 is None and adv >= 0.05 - 1e-15:
            dump5 = hold
        if hold <= 60:
            max60 = max(max60, adv)
        bars.append((hold, tt, adv, peak_fav))
        tt += MIN
    return {
        "peak_fav": peak_fav,
        "dump1": dump1,
        "dump5": dump5,
        "max60": max60,
        "reclaim_before_d5": reclaim_before_d5,
        "bars": bars,
    }


def classify(path, fire_lo, fire_hi, fire_adv, peak_cap, h60_min, d1_lo, d1_hi):
    d5 = path["dump5"]
    if d5 is None or d5 < fire_lo or d5 > fire_hi:
        return None
    if path["peak_fav"] >= peak_cap - 1e-15:
        return None
    if path["reclaim_before_d5"]:
        return None
    d1 = path["dump1"]
    if d1 is None or d1 < d1_lo or d1 > d1_hi:
        return None
    if path["max60"] < h60_min - 1e-15:
        return None
    for hold, ts, adv, _pk in path["bars"]:
        if hold < fire_lo:
            continue
        if hold > fire_hi:
            break
        if hold < d5:
            continue
        if adv >= fire_adv - 1e-15:
            return hold, ts, adv
    return None


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by_mode = {k: [] for k in VARIANTS}
    n_short = 0

    for lab in MONTHS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("side")) != "short":
                continue
            n_short += 1
            inst = t["inst"]
            entry = float(t["entry_px"])
            em = int(t["entry_ts"])
            exit_ms = int(t["exit_ts"])
            base_pnl = float(t.get("pnl") or 0)
            base_reason = str(t.get("reason") or "")
            px = float(t.get("px_ret") or 0)
            if abs(px) < 1e-12:
                continue
            scale = base_pnl / px
            by = load_bars(ib, inst, em, em + 8 * HOUR)
            path = walk(by, entry, em, exit_ms)
            for name, kw in VARIANTS.items():
                fired = classify(path, **kw)
                if not fired:
                    continue
                hold, ts, adv = fired
                if ts + 59_999 >= exit_ms:
                    continue  # fire not before baseline exit
                c = by[ts][3]
                block_px = (entry - c) / entry
                block_pnl = scale * block_px
                delta = block_pnl - base_pnl
                tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
                sym = inst.split("-")[0]
                seed = sym == "AIXBT" and str(t.get("entry_bj", "")).startswith("2025-01-11")
                by_mode[name].append(
                    {
                        "lab": lab,
                        "sym": sym,
                        "entry_bj": t.get("entry_bj"),
                        "hold": hold,
                        "dump5": path["dump5"],
                        "peak_pct": round(path["peak_fav"] * 100, 2),
                        "block_pnl": round(block_pnl, 2),
                        "base_pnl": round(base_pnl, 2),
                        "base_reason": base_reason,
                        "delta": round(delta, 2),
                        "tag": tag,
                        "seed": seed,
                    }
                )

    summary = {}
    print(f"n_short={n_short}  noblock=full baseline keep_trades pnl", flush=True)
    for name, rows in by_mode.items():
        n = len(rows)
        n_mis = sum(1 for r in rows if r["tag"] == "miskill")
        rate = (n_mis / n) if n else 0.0
        seed = any(r["seed"] for r in rows)
        sd = sum(r["delta"] for r in rows)
        summary[name] = {
            "n": n,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "sum_delta": round(sd, 2),
            "seed_kept": seed,
            "pass": bool(seed and n >= 5 and rate <= 0.20 + 1e-12),
            "rows": rows,
        }
        print(
            f"\n{name}: n={n} mis={n_mis} rate={rate:.0%} Δ={sd:+.1f} "
            f"seed={seed} PASS={summary[name]['pass']}",
            flush=True,
        )
        print(
            f"  {'tag':7} {'lab':5} {'sym':8} {'fire':>4} {'block':>8} {'base':>8} "
            f"{'reason':14} {'delta':>8}",
            flush=True,
        )
        for r in rows:
            print(
                f"  {r['tag']:7} {r['lab']:5} {r['sym']:8} {r['hold']:4d} "
                f"{r['block_pnl']:8.1f} {r['base_pnl']:8.1f} {r['base_reason']:14} "
                f"{r['delta']:8.1f}",
                flush=True,
            )

    out = {
        "note": (
            "2026-10-23 aixbt first5 screen; noblock = full baseline keep_trades pnl/reason "
            "(not SL+trail-only CF)"
        ),
        "n_short": n_short,
        "variants": summary,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n-> {OUT}", flush=True)


if __name__ == "__main__":
    main()
