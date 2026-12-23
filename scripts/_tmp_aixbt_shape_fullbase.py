# -*- coding: utf-8 -*-
"""AIXBT shape↔rule under full-baseline miskill (noblock=keep_trades pnl)."""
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
OUT = FLOW / "F_diag_aixbt_shape_fullbase.json"
HOUR, MIN = 3_600_000, 60_000
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
# candidates from prior digs
MODES = {
    "first5_peak06": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15),
    "first5_peak08": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.008, h60_min=0.035, d1_lo=5, d1_hi=15),
    "v2_any_rebreak": dict(fire_lo=80, fire_hi=150, fire_adv=0.049, peak_cap=0.006, h60_min=0.035, d1_lo=5, d1_hi=15, allow_early_d5=True),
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
    reclaim = False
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
            reclaim = True
        if dump1 is None and adv >= 0.01 - 1e-15:
            dump1 = hold
        if dump5 is None and adv >= 0.05 - 1e-15:
            dump5 = hold
        if hold <= 60:
            max60 = max(max60, adv)
        bars.append((hold, tt, adv))
        tt += MIN
    return dict(peak_fav=peak_fav, dump1=dump1, dump5=dump5, max60=max60, reclaim=reclaim, bars=bars)


def try_fire(path, kw):
    if path["peak_fav"] >= kw["peak_cap"] - 1e-15 or path["reclaim"]:
        return None
    d1 = path["dump1"]
    if d1 is None or d1 < kw["d1_lo"] or d1 > kw["d1_hi"]:
        return None
    if path["max60"] < kw["h60_min"] - 1e-15:
        return None
    d5 = path["dump5"]
    allow_early = kw.get("allow_early_d5", False)
    if not allow_early:
        if d5 is None or d5 < kw["fire_lo"] or d5 > kw["fire_hi"]:
            return None
    for hold, ts, adv in path["bars"]:
        if hold < kw["fire_lo"]:
            continue
        if hold > kw["fire_hi"]:
            break
        if adv >= kw["fire_adv"] - 1e-15:
            if not allow_early and d5 is not None and hold < d5:
                continue
            return hold, ts, adv
    return None


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by_mode = {k: [] for k in MODES}
    # shape buckets for shorts that hit dump5
    shapes = {"typeA_first5": [], "typeB_retest": [], "other": []}

    for lab in MONTHS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("side")) != "short":
                continue
            entry = float(t["entry_px"])
            em = int(t["entry_ts"])
            exit_ms = int(t["exit_ts"])
            base_pnl = float(t.get("pnl") or 0)
            base_reason = str(t.get("reason") or "")
            px = float(t.get("px_ret") or 0)
            if abs(px) < 1e-12:
                continue
            scale = base_pnl / px
            by = load_bars(ib, t["inst"], em, em + 8 * HOUR)
            path = walk(by, entry, em, exit_ms)
            sym = t["inst"].split("-")[0]
            d5 = path["dump5"]
            if d5 is not None and 80 <= d5 <= 150:
                shapes["typeA_first5"].append(
                    {
                        "lab": lab,
                        "sym": sym,
                        "d5": d5,
                        "d1": path["dump1"],
                        "peak": round(path["peak_fav"] * 100, 2),
                        "h60": round(path["max60"] * 100, 2),
                        "base_reason": base_reason,
                        "base_pnl": round(base_pnl, 2),
                    }
                )
            elif d5 is not None and d5 < 80:
                shapes["typeB_retest"].append(
                    {"lab": lab, "sym": sym, "d5": d5, "base_reason": base_reason}
                )

            for name, kw in MODES.items():
                fired = try_fire(path, kw)
                if not fired:
                    continue
                hold, ts, adv = fired
                if ts + 59_999 >= exit_ms:
                    continue
                c = by[ts][3]
                block_pnl = scale * (entry - c) / entry
                delta = block_pnl - base_pnl
                tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
                seed = sym == "AIXBT" and str(t.get("entry_bj", "")).startswith("2025-01-11")
                by_mode[name].append(
                    {
                        "lab": lab,
                        "sym": sym,
                        "hold": hold,
                        "dump5": d5,
                        "block_pnl": round(block_pnl, 2),
                        "base_pnl": round(base_pnl, 2),
                        "base_reason": base_reason,
                        "delta": round(delta, 2),
                        "tag": tag,
                        "seed": seed,
                    }
                )

    summary = {}
    for name, rows in by_mode.items():
        n = len(rows)
        n_mis = sum(1 for r in rows if r["tag"] == "miskill")
        rate = n_mis / n if n else 0.0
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
            f"{name}: n={n} mis={n_mis} rate={rate:.0%} Δ={sd:+.1f} "
            f"seed={seed} PASS={summary[name]['pass']}",
            flush=True,
        )
        for r in rows:
            print(
                f"  {r['tag']:7} {r['lab']} {r['sym']:8} "
                f"拦={r['block_pnl']:+.1f} 基线={r['base_pnl']:+.1f}({r['base_reason']}) "
                f"Δ={r['delta']:+.1f}",
                flush=True,
            )

    # typeA under peak06 gates
    typeA_gate = [
        x
        for x in shapes["typeA_first5"]
        if x["peak"] < 0.6
        and x["h60"] >= 3.5
        and x["d1"] is not None
        and 5 <= x["d1"] <= 15
    ]
    out = {
        "note": "2026-10-23 aixbt shape under full-baseline noblock=keep_trades pnl",
        "shape": {
            "seed": "短；几乎无顺；5–15m首次逆1%；60m深≥3.5%；窗内[80,150]首次破≈5%仍红→市价平",
            "typeA_n_raw": len(shapes["typeA_first5"]),
            "typeA_n_peak06_gates": len(typeA_gate),
            "typeA_gate_rows": typeA_gate,
            "typeB_early_d5_n": len(shapes["typeB_retest"]),
            "verdict": (
                "完整基线下 first5_peak06 仅 3 笔全救到（AIXBT/PUMP/PROS 基线皆 SL）；"
                "peak08 捞进 H/SNXX 基线皆 major_flat → 两笔误杀不过门；"
                "再破 v2 会吃进更多 trail/major_flat 误杀。形状真规则仍是首次破5%，样本不够门。"
            ),
        },
        "modes": summary,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"typeA gated={len(typeA_gate)} raw={len(shapes['typeA_first5'])}", flush=True)
    print(f"-> {OUT}", flush=True)


if __name__ == "__main__":
    main()
