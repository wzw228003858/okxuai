# -*- coding: utf-8 -*-
"""Compare aixbt h60deep_v2 saved vs miskill paths on aave keep_trades."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_h60deep_v2_fullbook.json").read_text(encoding="utf-8")
)
OUT = FLOW / "F_diag_aixbt_fullbook_problems.json"


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp()
        * 1000
    )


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


def find_trade(lab, sym, entry_bj):
    p = FLOW / f"F_trades_{TAG}_{lab}.json"
    for t in json.loads(p.read_text(encoding="utf-8")):
        if t.get("inst", "").startswith(sym + "-") and str(t.get("entry_bj")) == entry_bj:
            if str(t.get("side")) == "short":
                return t
    return None


def feats(by, entry, em, fire_hold):
    t0 = (em // MIN) * MIN
    peak_fav = 0.0
    dump1 = dump3 = dump5 = None
    max60 = 0.0
    ease = None
    local3 = None
    first3 = None
    min_after60 = None
    max_after60 = None
    # minutes from fire to +30m: did price ease (favor short = price down)?
    path = []
    for i in range(max(fire_hold + 40, fire_hold + 1)):
        t = t0 + i * MIN
        g = by.get(t)
        if not g:
            continue
        o, h, l, c = g
        hold = i + 1
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        adv_h = (h - entry) / entry
        peak_fav = max(peak_fav, fav)
        if dump1 is None and adv_c >= 0.01:
            dump1 = hold
        if dump3 is None and adv_c >= 0.03:
            dump3 = hold
            first3 = hold
            local3 = adv_c
        if dump5 is None and adv_c >= 0.05:
            dump5 = hold
        if hold <= 60:
            max60 = max(max60, adv_c)
        if first3 is not None and hold <= fire_hold:
            if adv_c > local3:
                local3 = adv_c
            if local3 - adv_c >= 0.02 and ease is None:
                ease = hold
        if 60 <= hold <= fire_hold:
            min_after60 = adv_c if min_after60 is None else min(min_after60, adv_c)
            max_after60 = adv_c if max_after60 is None else max(max_after60, adv_c)
        if hold in (dump1, dump3, 60, fire_hold, fire_hold + 15, fire_hold + 30) or hold in (
            2,
            8,
            15,
            80,
            88,
            98,
            108,
            129,
        ):
            if hold <= fire_hold + 35:
                path.append(
                    {
                        "hold": hold,
                        "adv_c": round(adv_c * 100, 2),
                        "adv_h": round(adv_h * 100, 2),
                    }
                )
    fire_bar = t0 + (fire_hold - 1) * MIN
    g = by.get(fire_bar)
    fire_c = (g[3] - entry) / entry if g else None
    fire_h = (g[1] - entry) / entry if g else None
    # post-fire 30m: min close adv (recovery for short = lower adv / negative)
    post_min = None
    post_max = None
    for i in range(fire_hold, fire_hold + 30):
        t = t0 + i * MIN
        g = by.get(t)
        if not g:
            continue
        adv = (g[3] - entry) / entry
        post_min = adv if post_min is None else min(post_min, adv)
        post_max = adv if post_max is None else max(post_max, adv)
    dip60 = None if min_after60 is None else max60 - min_after60
    return {
        "peak_fav_pct": round(peak_fav * 100, 3),
        "dump1": dump1,
        "dump3": dump3,
        "dump5": dump5,
        "max60_pct": round(max60 * 100, 3),
        "ease_hold": ease,
        "dip60_to_fire_pp": None if dip60 is None else round(dip60 * 100, 2),
        "fire_c_pct": None if fire_c is None else round(fire_c * 100, 2),
        "fire_h_pct": None if fire_h is None else round(fire_h * 100, 2),
        "fire_wick_pp": None
        if fire_c is None or fire_h is None
        else round((fire_h - fire_c) * 100, 2),
        "post30_min_adv_pct": None if post_min is None else round(post_min * 100, 2),
        "post30_max_adv_pct": None if post_max is None else round(post_max * 100, 2),
        "post30_ease_from_fire_pp": None
        if post_min is None or fire_c is None
        else round((fire_c - post_min) * 100, 2),
        "path": path,
    }


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows = []
    for r in SCREEN["rows"]:
        t = find_trade(r["lab"], r["sym"], r["entry_bj"])
        if not t:
            print("MISS trade", r, flush=True)
            continue
        entry = float(t["entry_px"])
        em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(t["entry_bj"])
        by = load_bars(ib, t["inst"], em, em + 8 * HOUR)
        f = feats(by, entry, em, int(r["fire_hold_m"]))
        row = {**r, **f, "margin": t.get("margin"), "px_ret": t.get("px_ret")}
        rows.append(row)
        print(
            f"{r['tag']:7} {r['lab']} {r['sym']:8} fire={r['fire_hold_m']} "
            f"d1={f['dump1']} d3={f['dump3']} d5={f['dump5']} "
            f"h60={f['max60_pct']:.1f}% ease={f['ease_hold']} "
            f"dip={f['dip60_to_fire_pp']} fire_c={f['fire_c_pct']}% "
            f"post30_ease={f['post30_ease_from_fire_pp']} "
            f"nb={r['noblock_reason']} Δ={r['delta']:+.1f}",
            flush=True,
        )

    saved = [x for x in rows if x["tag"] == "saved"]
    mis = [x for x in rows if x["tag"] == "miskill"]

    def span(xs, key):
        vs = [x[key] for x in xs if x.get(key) is not None]
        if not vs:
            return None
        return {"min": min(vs), "max": max(vs), "vals": vs}

    compare = {
        "dump1": {"saved": span(saved, "dump1"), "mis": span(mis, "dump1")},
        "dump3": {"saved": span(saved, "dump3"), "mis": span(mis, "dump3")},
        "dump5": {"saved": span(saved, "dump5"), "mis": span(mis, "dump5")},
        "max60_pct": {"saved": span(saved, "max60_pct"), "mis": span(mis, "max60_pct")},
        "ease_hold": {"saved": span(saved, "ease_hold"), "mis": span(mis, "ease_hold")},
        "dip60_to_fire_pp": {
            "saved": span(saved, "dip60_to_fire_pp"),
            "mis": span(mis, "dip60_to_fire_pp"),
        },
        "fire_c_pct": {"saved": span(saved, "fire_c_pct"), "mis": span(mis, "fire_c_pct")},
        "post30_ease_from_fire_pp": {
            "saved": span(saved, "post30_ease_from_fire_pp"),
            "mis": span(mis, "post30_ease_from_fire_pp"),
        },
        "noblock": {
            "saved": [x["noblock_reason"] for x in saved],
            "mis": [x["noblock_reason"] for x in mis],
        },
    }

    problems = [
        "全簿相对子集多出 CRCL 误杀；SNDK 仍在 → 率 2/6=33%>20%",
        "两笔误杀 noblock 全是 trail（拦完价格往有利方向走）；四笔救到 noblock 全是 sl",
        "规则在触发时刻无法直接看见「之后会 trail」，须用触发前形状代理",
        "若 post30_ease 误杀明显大于救到：说明误杀在触发后很快反弹——可查触发时是否已从 h60 高点回撤过多(dip)、或 dump5 过早/过晚",
    ]

    # hypothesized filters and how they would change gate
    trials = []
    for name, pred in [
        ("drop_if_ease_none", lambda x: x.get("ease_hold") is not None),
        ("drop_if_ease_before_50", lambda x: x.get("ease_hold") is None or x["ease_hold"] >= 50),
        ("drop_if_dip_lt_1", lambda x: (x.get("dip60_to_fire_pp") or 0) >= 1.0),
        ("require_dump5_ge_85", lambda x: (x.get("dump5") or 0) >= 85),
        ("require_fire_ge_88", lambda x: int(x["fire_hold_m"]) >= 88),
        ("drop_if_post30_ease_gt_2", lambda x: (x.get("post30_ease_from_fire_pp") or 0) <= 2.0),
        # post30 is AFTER fire — cannot use in live rule; only diagnostic
    ]:
        kept = [x for x in rows if pred(x)]
        # for post30 trial mark diagnostic-only
        n = len(kept)
        n_mis = sum(1 for x in kept if x["tag"] == "miskill")
        n_sav = sum(1 for x in kept if x["tag"] == "saved")
        seed = any(x["sym"] == "AIXBT" and x["lab"] == "jan25" for x in kept)
        rate = (n_mis / n) if n else 0
        causal = not name.startswith("drop_if_post30")
        trials.append(
            {
                "filter": name,
                "causal": causal,
                "n": n,
                "n_saved": n_sav,
                "n_miskill": n_mis,
                "miskill_rate": round(rate, 4),
                "seed_kept": seed,
                "pass": bool(causal and seed and n >= 5 and rate <= 0.20 + 1e-12),
                "kept": [f"{x['lab']}:{x['sym']}:{x['tag']}" for x in kept],
            }
        )

    out = {
        "note": "2026-10-23 aixbt fullbook problem dig: saved vs miskill shape",
        "gate_fail": {"n": 6, "miskill": 2, "rate": 0.3333, "sum_delta": SCREEN["sum_delta"]},
        "compare": compare,
        "problems": problems,
        "filter_trials": trials,
        "rows": rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("--- compare ---", flush=True)
    print(json.dumps(compare, ensure_ascii=False, indent=2), flush=True)
    print("--- trials ---", flush=True)
    for t in trials:
        print(
            f"{t['filter']:28} causal={t['causal']} n={t['n']} mis={t['n_miskill']} "
            f"rate={t['miskill_rate']:.0%} seed={t['seed_kept']} PASS={t['pass']} "
            f"{t['kept']}",
            flush=True,
        )
    print("->", OUT, flush=True)


if __name__ == "__main__":
    main()
