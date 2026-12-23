# -*- coding: utf-8 -*-
"""On v2 hits, compute path flags and search gate-passing filters (seed must stay)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
MIN, HOUR = 60_000, 3_600_000
TAG = "A_bj01_sm_slv06_pnut"


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = tuple(float(x) for x in r[1:5])
            except Exception:
                continue
        href += HOUR
    return by


def path_flags(by, entry_px, em, fire_t):
    peak = mae = 0.0
    saw2 = saw3 = False
    t3 = None
    green2 = ease2_m1 = ease2_m05 = False
    ease3 = False
    max_rc_after2 = -9.0
    tt = em
    while tt <= fire_t:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        _o, h, l, c = got
        if min(h, l, c) <= 0:
            tt += MIN
            continue
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        peak = max(peak, fav)
        mae = max(mae, adv)
        if mae >= 0.02:
            saw2 = True
        if mae >= 0.03 and t3 is None:
            saw3 = True
            t3 = tt
        if saw2:
            max_rc_after2 = max(max_rc_after2, rc)
            if rc >= 0:
                green2 = True
            if rc > -0.01:
                ease2_m1 = True
            if rc > -0.005:
                ease2_m05 = True
        if saw3 and rc > -0.015:
            ease3 = True
        tt += MIN
    mae3_to_fire = None if t3 is None else (fire_t - t3) // MIN
    return {
        "green2": green2,
        "ease2_m1": ease2_m1,
        "ease2_m05": ease2_m05,
        "ease3": ease3,
        "mae3_to_fire": mae3_to_fire,
        "peak": peak,
        "max_rc2": max_rc_after2,
        "hold": (fire_t - em) // MIN + 1,
        "rc_fire": None,
    }


def main():
    v2 = json.loads((FLOW / "F_probe_bj01_fart_exit_screen_v2.json").read_text(encoding="utf-8"))
    keep_ms = ovn._ms(ovn._win("jan25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4)
    ib.drop_cache_daily = False

    trades = {}
    for lab in {h["lab"] for h in v2["hits"]}:
        for t in json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8")):
            trades[(lab, t["inst"], str(t.get("entry_bj") or "")[:19])] = t

    rows = []
    for h in v2["hits"]:
        t = trades.get((h["lab"], h["inst"], h["entry_bj"][:19]))
        if not t:
            continue
        et = float(t["entry_ts"])
        xt = float(t["exit_ts"])
        if et < 1e12:
            et *= 1000
            xt *= 1000
        em = int(et) // MIN * MIN
        fire_t = em + (h["hold_m_fire"] - 1) * MIN
        by = load_bars(ib, h["inst"], em, int(xt))
        f = path_flags(by, float(t["entry_px"]), em, fire_t)
        f.update(
            {
                "lab": h["lab"],
                "inst": h["inst"],
                "tag": h["tag"],
                "delta": h["delta"],
                "rc_pct": h["rc_pct"],
                "hold_m_fire": h["hold_m_fire"],
                "peak_pct": h["peak_pct"],
                "base_reason": h["base_reason"],
                "seed": "FARTCOIN" in h["inst"] and h["entry_bj"].startswith("2025-02-23"),
            }
        )
        rows.append(f)

    def eval_filter(name, pred):
        sub = [r for r in rows if pred(r)]
        if not any(r["seed"] for r in sub):
            return
        n = len(sub)
        n_mis = sum(1 for r in sub if r["tag"] == "miskill")
        # also near-tie: |delta|<1 count as tie not mis
        n_mis_nt = sum(1 for r in sub if r["tag"] == "miskill" and abs(r["delta"]) >= 1)
        rate = n_mis / n if n else 0
        rate_nt = n_mis_nt / n if n else 0
        gate = n >= 5 and rate <= 0.20
        gate_nt = n >= 5 and rate_nt <= 0.20
        if gate or gate_nt or n <= 8:
            print(
                f"{name}: n={n} mis={n_mis}({rate:.0%}) mis_nt={n_mis_nt}({rate_nt:.0%}) "
                f"GATE={'PASS' if gate else 'fail'} GATEnt={'PASS' if gate_nt else 'fail'} "
                f"sumΔ={sum(r['delta'] for r in sub):+.1f}"
            )
            if n <= 12:
                for r in sub:
                    print(
                        f"  {r['tag'][:3]} {r['lab']} {r['inst'][:14]} "
                        f"hold={r['hold_m_fire']} d={r['delta']:+.1f} {r['base_reason']}"
                    )

    print("total v2 rows", len(rows), "seed in", sum(1 for r in rows if r["seed"]))
    eval_filter("green2 & ~ease3", lambda r: r["green2"] and not r["ease3"])
    eval_filter("ease2_m05 & ~ease3", lambda r: r["ease2_m05"] and not r["ease3"])
    eval_filter("ease2_m1 & ~ease3", lambda r: r["ease2_m1"] and not r["ease3"])
    eval_filter("green2 & mae3to<=45", lambda r: r["green2"] and r["mae3_to_fire"] is not None and r["mae3_to_fire"] <= 45)
    eval_filter("green2 & mae3to<=90", lambda r: r["green2"] and r["mae3_to_fire"] is not None and r["mae3_to_fire"] <= 90)
    eval_filter("green2 & hold<=240", lambda r: r["green2"] and r["hold_m_fire"] <= 240)
    eval_filter("green2 & hold<=360", lambda r: r["green2"] and r["hold_m_fire"] <= 360)
    eval_filter("green2 & ~ease3 & hold<=500", lambda r: r["green2"] and not r["ease3"] and r["hold_m_fire"] <= 500)
    eval_filter("ease2_m05 & ~ease3 & hold<=180", lambda r: r["ease2_m05"] and not r["ease3"] and r["hold_m_fire"] <= 180)
    eval_filter("ease2_m05 & ~ease3 & hold<=300", lambda r: r["ease2_m05"] and not r["ease3"] and r["hold_m_fire"] <= 300)
    eval_filter("green2 & peak>=0.5", lambda r: r["green2"] and r["peak_pct"] >= 0.5)
    eval_filter("green2 & peak>=0.7", lambda r: r["green2"] and r["peak_pct"] >= 0.7)
    eval_filter("ease2_m1 & ~ease3 & peak>=0.5", lambda r: r["ease2_m1"] and not r["ease3"] and r["peak_pct"] >= 0.5)
    eval_filter("ease2_m1 & ~ease3 & peak>=0.7", lambda r: r["ease2_m1"] and not r["ease3"] and r["peak_pct"] >= 0.7)
    eval_filter("ease2_m1 & mae3to<=30", lambda r: r["ease2_m1"] and r["mae3_to_fire"] is not None and r["mae3_to_fire"] <= 30)
    eval_filter("ease2_m1 & mae3to<=45", lambda r: r["ease2_m1"] and r["mae3_to_fire"] is not None and r["mae3_to_fire"] <= 45)
    eval_filter("green2 | (ease2_m05 & peak>=0.8)", lambda r: r["green2"] or (r["ease2_m05"] and r["peak_pct"] >= 0.8))
    eval_filter("(green2|ease2_m05) & ~ease3 & peak>=0.5", lambda r: (r["green2"] or r["ease2_m05"]) and not r["ease3"] and r["peak_pct"] >= 0.5)
    eval_filter("green2 & ~ease3 | seed", lambda r: (r["green2"] and not r["ease3"]) or r["seed"])


if __name__ == "__main__":
    main()
