# -*- coding: utf-8 -*-
"""Omissions audit: how many Type-A first5 exist if we relax each gate."""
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
SL, TRAIL_ARM, TRAIL_GAP = 0.10, 0.03, 0.005
MAX_AHEAD_H = 72
OUT = FLOW / "F_diag_aixbt_first5_omissions.json"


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


def cf_continue(by, entry, from_ts, peak0):
    """Short px_ret = (entry - exit) / entry (adverse → negative)."""
    peak = float(peak0)
    t0 = (int(from_ts) // MIN) * MIN + MIN
    end = t0 + MAX_AHEAD_H * HOUR
    tt, last_c, last_ts = t0, entry, int(from_ts)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        o, h, l, c = got
        last_c, last_ts = c, tt
        fav = (entry - l) / entry
        adv = (h - entry) / entry
        rc = (entry - c) / entry
        peak = max(peak, fav)
        if adv >= SL - 1e-15:
            ret = (entry - o) / entry if (o - entry) / entry >= SL - 1e-15 else -SL
            return ret, "sl", tt + 59_999
        if peak >= TRAIL_ARM - 1e-15 and rc <= peak - TRAIL_GAP + 1e-15:
            return rc, "trail", tt + 59_999
        tt += MIN
    return (entry - last_c) / entry, "timeout", last_ts + 59_999


def scale(t, block_px, noblock_px):
    px = float(t.get("px_ret") or 0)
    pnl = float(t.get("pnl") or 0)
    if abs(px) < 1e-12:
        return 0.0, 0.0
    m = pnl / px
    return block_px * m, noblock_px * m


def peak_before(by, entry, em, fire_bar):
    t0 = (em // MIN) * MIN
    peak = 0.0
    tt = t0
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            peak = max(peak, (entry - got[2]) / entry)
        tt += MIN
    return peak


def classify(path, fire_lo, fire_hi, fire_adv, peak_cap, h60_min, d1_lo, d1_hi):
    """Return fire (hold,ts,adv) if Type-A first dump5 lands in window and gates pass."""
    d5 = path["dump5"]
    if d5 is None:
        return None, "no_dump5"
    if d5 < fire_lo:
        return None, "early_dump5"
    if d5 > fire_hi:
        return None, "late_dump5"
    if path["peak_fav"] >= peak_cap - 1e-15:
        return None, "peak"
    if path["reclaim_before_d5"]:
        return None, "reclaim"
    d1 = path["dump1"]
    if d1 is None or d1 < d1_lo or d1 > d1_hi:
        return None, "dump1"
    if path["max60"] < h60_min - 1e-15:
        return None, "h60"
    # fire at first close >= fire_adv which should be dump5 bar if fire_adv<=5%
    for hold, ts, adv, _pk in path["bars"]:
        if hold < fire_lo:
            continue
        if hold > fire_hi:
            break
        if hold < d5:
            continue
        if adv >= fire_adv - 1e-15:
            return (hold, ts, adv), "ok"
    return None, "no_fire_adv"


VARIANTS = {
    "base": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15),
    "fire_lo70": dict(fire_lo=70, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15),
    "fire_adv045": dict(fire_lo=80, fire_hi=150, fire_adv=0.045, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15),
    "peak08": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.008, h60_min=0.035, d1_lo=5, d1_hi=15),
    "h60_03": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.03, d1_lo=5, d1_hi=15),
    "d1_5_20": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=20),
    "d1_any": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=1, d1_hi=30),
    "no_h60": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.0, d1_lo=5, d1_hi=15),
    "only_first5_window": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.05, h60_min=0.0, d1_lo=1, d1_hi=200),
    "lo70_adv045_d120": dict(fire_lo=70, fire_hi=160, fire_adv=0.045, peak_cap=0.008, h60_min=0.03, d1_lo=5, d1_hi=20),
}


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    # collect Type-A candidates under loosest first for kill reasons under base
    kill_base = {}
    rows_by = {k: [] for k in VARIANTS}
    n_short = 0
    n_early = n_late = n_inwin = 0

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
            by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
            path = walk(by, entry, em, exit_ms)
            d5 = path["dump5"]
            if d5 is not None and d5 < 80:
                n_early += 1
            elif d5 is not None and d5 > 150:
                n_late += 1
            elif d5 is not None:
                n_inwin += 1

            # base kill reason for in-window first5
            fired, reason = classify(path, **VARIANTS["base"])
            if d5 is not None and 80 <= d5 <= 150:
                kill_base[reason] = kill_base.get(reason, 0) + 1

            for name, kw in VARIANTS.items():
                fired, reason = classify(path, **kw)
                if not fired:
                    continue
                hold, ts, adv = fired
                if ts + 59_999 >= exit_ms:
                    continue
                c = by[ts][3]
                block_px = (entry - c) / entry
                peak0 = peak_before(by, entry, em, ts)
                noblock_px, noblock_reason, _ = cf_continue(by, entry, ts, peak0)
                bp, np_ = scale(t, block_px, noblock_px)
                delta = bp - np_
                tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
                sym = inst.split("-")[0]
                seed = sym == "AIXBT" and str(t.get("entry_bj", "")).startswith("2025-01-11")
                rows_by[name].append(
                    {
                        "lab": lab,
                        "sym": sym,
                        "hold": hold,
                        "dump5": d5,
                        "dump1": path["dump1"],
                        "max60": round(path["max60"] * 100, 2),
                        "peak": round(path["peak_fav"] * 100, 2),
                        "tag": tag,
                        "delta": round(delta, 2),
                        "nb": noblock_reason,
                        "seed": seed,
                    }
                )

    summary = {}
    for name, rows in rows_by.items():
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
            f"{name:22} n={n:2} mis={n_mis} rate={rate:.0%} Δ={sd:+.1f} "
            f"seed={seed} PASS={summary[name]['pass']}",
            flush=True,
        )
        for r in rows:
            print(
                f"  {r['tag']:7} {r['lab']} {r['sym']:8} h={r['hold']} d5={r['dump5']} "
                f"d1={r['dump1']} h60={r['max60']}% pk={r['peak']}% nb={r['nb']} Δ={r['delta']:+.1f}",
                flush=True,
            )

    out = {
        "note": "first5 omissions: relax gates to find more Type-A without retest",
        "n_short": n_short,
        "dump5_bucket": {"early_lt80": n_early, "in_80_150": n_inwin, "late_gt150": n_late},
        "kill_reasons_in_window_under_base": kill_base,
        "variants": summary,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"dump5 buckets early={n_early} in={n_inwin} late={n_late}", flush=True)
    print(f"base kill (in-window d5): {kill_base}", flush=True)
    print(f"-> {OUT}", flush=True)


if __name__ == "__main__":
    main()
