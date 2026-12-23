# -*- coding: utf-8 -*-
"""Shape dig: SNXX miskill vs peak08 saves (AIXBT/H/PUMP/PROS)."""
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
OUT = FLOW / "F_diag_aixbt_snxx_vs_peak08_saves.json"

# from peak08 rows
LEGS = [
    ("jan25", "AIXBT", "saved"),
    ("jul25", "H", "saved"),
    ("sep25", "PUMP", "saved"),
    ("may26", "PROS", "saved"),
    ("aug26", "SNXX", "miskill"),
]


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


def dig(by, entry, em, exit_ms, fire_hold):
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    peak_hold = None
    dump1 = dump3 = dump5 = None
    max60 = max30 = max90 = 0.0
    # path to fire
    after_d1_min = None
    after_d3_min = None
    # minutes adverse close >= 3% / 4% before fire
    n_ge3 = n_ge4 = n_ge45 = 0
    # first time peak >= 0.5%
    peak05_hold = None
    # grind: hold of max60
    max60_hold = None
    # slope dump1 -> dump5
    bars_to_fire = []
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        _o, h, l, c = got
        hold = (tt - t0) // MIN + 1
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        adv_h = (h - entry) / entry
        if fav > peak_fav + 1e-15:
            peak_fav = fav
            peak_hold = hold
        if peak05_hold is None and peak_fav >= 0.005 - 1e-15:
            peak05_hold = hold
        if dump1 is None and adv_c >= 0.01 - 1e-15:
            dump1 = hold
        if dump3 is None and adv_c >= 0.03 - 1e-15:
            dump3 = hold
        if dump5 is None and adv_c >= 0.05 - 1e-15:
            dump5 = hold
        if hold <= 30:
            max30 = max(max30, adv_c)
        if hold <= 60:
            if adv_c >= max60 - 1e-15:
                max60 = adv_c
                max60_hold = hold
        if hold <= 90:
            max90 = max(max90, adv_c)
        if hold <= fire_hold:
            if adv_c >= 0.03 - 1e-15:
                n_ge3 += 1
            if adv_c >= 0.04 - 1e-15:
                n_ge4 += 1
            if adv_c >= 0.045 - 1e-15:
                n_ge45 += 1
            if dump1 is not None and hold > dump1:
                after_d1_min = adv_c if after_d1_min is None else min(after_d1_min, adv_c)
            if dump3 is not None and hold > dump3 and hold < (dump5 or fire_hold + 1):
                after_d3_min = adv_c if after_d3_min is None else min(after_d3_min, adv_c)
            bars_to_fire.append((hold, adv_c, fav, adv_h))
        if hold > fire_hold + 120 and dump5 is not None:
            break
        tt += MIN

    # post-fire path summary (next 60/120m max fav / min adv for trail story)
    post_peak = peak_fav
    post_min_adv = None
    post_max_fav = peak_fav
    trail_arm_hold = None
    tt = t0 + fire_hold * MIN
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        hold = (tt - t0) // MIN + 1
        if hold <= fire_hold:
            tt += MIN
            continue
        _o, h, l, c = got
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        post_peak = max(post_peak, fav)
        post_max_fav = max(post_max_fav, fav)
        post_min_adv = adv_c if post_min_adv is None else min(post_min_adv, adv_c)
        if trail_arm_hold is None and fav >= 0.03 - 1e-15:
            trail_arm_hold = hold
        if hold > fire_hold + 360:
            break
        tt += MIN

    # bounce after dump3 before dump5: max ease from local peak
    ease_d3 = None
    if dump3 is not None:
        local = None
        for hold, adv_c, _f, _ah in bars_to_fire:
            if hold < dump3:
                continue
            if dump5 is not None and hold >= dump5:
                break
            if local is None or adv_c > local:
                local = adv_c
            if local is not None:
                e = local - adv_c
                ease_d3 = e if ease_d3 is None else max(ease_d3, e)

    # time dump1->dump5, dump3->dump5
    span_15 = None if dump1 is None or dump5 is None else dump5 - dump1
    span_35 = None if dump3 is None or dump5 is None else dump5 - dump3

    # adverse at fire close
    fire_adv = None
    for hold, adv_c, _f, _ah in bars_to_fire:
        if hold == fire_hold:
            fire_adv = adv_c

    # fraction of pre-fire bars with close still red (adv>0)
    if bars_to_fire:
        n_red = sum(1 for _h, a, _f, _ah in bars_to_fire if a > 0)
        red_frac = n_red / len(bars_to_fire)
    else:
        red_frac = None

    return {
        "dump1": dump1,
        "dump3": dump3,
        "dump5": dump5,
        "fire_hold": fire_hold,
        "fire_adv_pct": None if fire_adv is None else round(fire_adv * 100, 2),
        "peak_fav_pct": round(peak_fav * 100, 2),
        "peak_hold": peak_hold,
        "peak05_hold": peak05_hold,
        "max30_pct": round(max30 * 100, 2),
        "max60_pct": round(max60 * 100, 2),
        "max60_hold": max60_hold,
        "max90_pct": round(max90 * 100, 2),
        "span_d1_d5": span_15,
        "span_d3_d5": span_35,
        "after_d1_min_pct": None if after_d1_min is None else round(after_d1_min * 100, 2),
        "after_d3_min_pct": None if after_d3_min is None else round(after_d3_min * 100, 2),
        "ease_d3_pp": None if ease_d3 is None else round(ease_d3 * 100, 2),
        "n_ge3_before_fire": n_ge3,
        "n_ge4_before_fire": n_ge4,
        "n_ge45_before_fire": n_ge45,
        "red_frac_to_fire": None if red_frac is None else round(red_frac, 3),
        "post_max_fav_pct": round(post_max_fav * 100, 2),
        "post_min_adv_pct": None if post_min_adv is None else round(post_min_adv * 100, 2),
        "trail_arm_hold": trail_arm_hold,
    }


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    peak08 = json.loads((FLOW / "F_diag_aixbt_first5_omissions.json").read_text(encoding="utf-8"))
    fire_map = {
        (r["lab"], r["sym"]): r for r in peak08["variants"]["peak08"]["rows"]
    }
    rows = []
    for lab, sym, tag in LEGS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        # match by fire from peak08 + entry near
        fr = fire_map[(lab, sym)]
        # find trade: short, sym, whose path has dump5 == fr dump5 roughly
        cands = [
            t
            for t in trades
            if t.get("side") == "short" and str(t.get("inst", "")).startswith(sym + "-")
        ]
        # pick by scanning dump5
        best = None
        for t in cands:
            em = int(t["entry_ts"])
            exit_ms = int(t["exit_ts"])
            entry = float(t["entry_px"])
            by = load_bars(ib, t["inst"], em, em + 80 * HOUR)
            # quick dump5
            t0 = (em // MIN) * MIN
            d5 = None
            tt = t0
            while tt <= exit_ms and (tt - t0) // MIN < 200:
                got = by.get(tt)
                if got and got[0] > 0 and tt + 59_999 >= em:
                    hold = (tt - t0) // MIN + 1
                    if (got[3] - entry) / entry >= 0.05 - 1e-15:
                        d5 = hold
                        break
                tt += MIN
            if d5 == fr["dump5"]:
                best = t
                break
        if best is None and cands:
            best = cands[0]
        t = best
        em = int(t["entry_ts"])
        exit_ms = int(t["exit_ts"])
        entry = float(t["entry_px"])
        by = load_bars(ib, t["inst"], em, em + 80 * HOUR)
        shape = dig(by, entry, em, exit_ms, int(fr["hold"]))
        row = {
            "lab": lab,
            "sym": sym,
            "tag": tag,
            "delta": fr["delta"],
            "nb": fr["nb"],
            "entry_bj": t.get("entry_bj"),
            "exit_bj": t.get("exit_bj"),
            "base_reason": t.get("reason"),
            "base_pnl": t.get("pnl"),
            **shape,
        }
        rows.append(row)
        print(
            f"{tag:7} {lab} {sym:8} pk={shape['peak_fav_pct']}%@{shape['peak_hold']} "
            f"d1={shape['dump1']} d3={shape['dump3']} d5={shape['dump5']} "
            f"span35={shape['span_d3_d5']} ease_d3={shape['ease_d3_pp']} "
            f"n_ge4={shape['n_ge4_before_fire']} post_fav={shape['post_max_fav_pct']}% "
            f"arm={shape['trail_arm_hold']} nb={fr['nb']} Δ={fr['delta']:+.1f}",
            flush=True,
        )

    # contrast hints
    sn = next(r for r in rows if r["sym"] == "SNXX")
    saves = [r for r in rows if r["tag"] == "saved"]
    hints = []
    for k in (
        "peak_fav_pct",
        "peak_hold",
        "peak05_hold",
        "dump3",
        "span_d3_d5",
        "ease_d3_pp",
        "max30_pct",
        "max60_pct",
        "n_ge4_before_fire",
        "n_ge45_before_fire",
        "red_frac_to_fire",
        "post_max_fav_pct",
        "trail_arm_hold",
        "after_d3_min_pct",
    ):
        sv = [r[k] for r in saves if r[k] is not None]
        if not sv or sn[k] is None:
            continue
        smin, smax = min(sv), max(sv)
        outside = sn[k] < smin - 1e-9 or sn[k] > smax + 1e-9
        hints.append(
            {
                "field": k,
                "snxx": sn[k],
                "saves_min": smin,
                "saves_max": smax,
                "outside_saves_range": outside,
            }
        )

    out = {
        "note": "SNXX vs peak08 saves shape contrast",
        "rows": rows,
        "fields_outside_saves_range": [h for h in hints if h["outside_saves_range"]],
        "all_field_compare": hints,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nfields outside saves range:", flush=True)
    for h in out["fields_outside_saves_range"]:
        print(f"  {h['field']}: SNXX={h['snxx']} saves=[{h['saves_min']},{h['saves_max']}]", flush=True)
    print(f"-> {OUT}", flush=True)


if __name__ == "__main__":
    main()
