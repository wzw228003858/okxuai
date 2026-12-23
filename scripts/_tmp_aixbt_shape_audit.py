# -*- coding: utf-8 -*-
"""Audit AIXBT 1/11 seed path + compare dump>=5 hits for missed shape features."""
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
HOUR, MIN = 3_600_000, 60_000
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
)
BLOCK = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)
OUT = FLOW / "F_diag_aixbt_shape_audit.json"


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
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


def analyze(by, entry, em, exit_ms):
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    peak_fav_hold = None
    dump1 = dump2 = dump3 = dump4 = dump5 = None
    reclaim_hold = None
    # after first touch of each thr: max ease (local_peak - px)
    state = {}
    for thr in (0.01, 0.02, 0.03, 0.04, 0.05):
        state[thr] = {"first": None, "local": None, "max_ease": 0.0, "ease_hold": None}
    # streak of closes still adverse >=3%
    streak3 = 0
    max_streak3 = 0
    # time from dump1 to first5
    # minutes spent with close still red (adv>0) before first5
    red_before5 = 0
    # did price ease under 2% after having been >=3%?
    under2_after3 = False
    under1_after3 = False
    # max close adv before hold 60 / 90
    max_adv_h60 = 0.0
    max_adv_h90 = 0.0
    # SL touch
    sl_hold = None
    path = []
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59999 < em:
            tt += MIN
            continue
        o, h, l, c = got
        hold = (tt - t0) // MIN + 1
        fav = (entry - l) / entry
        adv_h = (h - entry) / entry
        adv_c = (c - entry) / entry
        if fav > peak_fav:
            peak_fav = fav
            peak_fav_hold = hold
        if adv_h >= 0.10 - 1e-15 and sl_hold is None:
            sl_hold = hold
        for thr, st in state.items():
            if st["first"] is None and adv_c >= thr - 1e-15:
                st["first"] = hold
                st["local"] = adv_c
            if st["first"] is not None:
                if adv_c > st["local"]:
                    st["local"] = adv_c
                ease = st["local"] - adv_c
                if ease > st["max_ease"]:
                    st["max_ease"] = ease
                    st["ease_hold"] = hold
        if dump1 is None and adv_c >= 0.01:
            dump1 = hold
        if dump2 is None and adv_c >= 0.02:
            dump2 = hold
        if dump3 is None and adv_c >= 0.03:
            dump3 = hold
        if dump4 is None and adv_c >= 0.04:
            dump4 = hold
        if dump5 is None and adv_c >= 0.05:
            dump5 = hold
        if dump1 is not None and c <= entry and reclaim_hold is None:
            reclaim_hold = hold
        if dump3 is not None and dump5 is None:
            if adv_c < 0.02:
                under2_after3 = True
            if adv_c < 0.01:
                under1_after3 = True
        if dump5 is None and adv_c > 0:
            red_before5 += 1
        if hold <= 60:
            max_adv_h60 = max(max_adv_h60, adv_c)
        if hold <= 90:
            max_adv_h90 = max(max_adv_h90, adv_c)
        if adv_c >= 0.03:
            streak3 += 1
            max_streak3 = max(max_streak3, streak3)
        else:
            streak3 = 0
        if hold in (2, 8, 15, 30, 60, 70, 80, 88, 90, 100, 105) or hold == dump5:
            path.append(
                {
                    "hold": hold,
                    "adv_c_pct": round(adv_c * 100, 3),
                    "adv_h_pct": round(adv_h * 100, 3),
                    "fav_peak_pct": round(peak_fav * 100, 3),
                }
            )
        tt += MIN

    def pack(thr):
        st = state[thr]
        return {
            "first_hold": st["first"],
            "max_ease_pp": round(st["max_ease"] * 100, 3),
            "ease_hold": st["ease_hold"],
        }

    return {
        "peak_fav_pct": round(peak_fav * 100, 3),
        "peak_fav_hold": peak_fav_hold,
        "dump1": dump1,
        "dump2": dump2,
        "dump3": dump3,
        "dump4": dump4,
        "dump5": dump5,
        "reclaim_hold": reclaim_hold,
        "sl_hold": sl_hold,
        "under2_after3": under2_after3,
        "under1_after3": under1_after3,
        "max_adv_h60_pct": round(max_adv_h60 * 100, 3),
        "max_adv_h90_pct": round(max_adv_h90 * 100, 3),
        "max_streak3": max_streak3,
        "red_bars_before5": red_before5,
        "mins_dump1_to5": (dump5 - dump1) if dump1 and dump5 else None,
        "after1": pack(0.01),
        "after3": pack(0.03),
        "after4": pack(0.04),
        "milestones": path,
    }


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    bmap = {(r["lab"], r["sym"], int(r["fire_hold_m"])): r for r in BLOCK["rows"]}

    # seed + all dump>=5 loose hits
    want = []
    for h in SCREEN["all_hits"]:
        if int(h.get("dump_hold_m") or 0) >= 5:
            want.append(h)
    # ensure seed
    seed = next(
        h
        for h in SCREEN["all_hits"]
        if h["sym"] == "AIXBT" and h["lab"] == "jan25"
    )
    if seed not in want:
        want.insert(0, seed)

    rows = []
    for h in want:
        em = bj_ms(h["entry_bj"])
        exit_ms = bj_ms(h["exit_bj"])
        by = load_bars(ib, h["inst"], em, em + 8 * HOUR)
        tt = (em // MIN) * MIN
        entry = by.get(tt, (None,))[0]
        if not entry:
            continue
        feats = analyze(by, entry, em, exit_ms)
        key = (h["lab"], h["sym"], int(h["fire_hold_m"]))
        b = bmap.get(key)
        delta = b["delta"] if b else None
        tag = None
        if b:
            if b["delta"] > 0:
                tag = "good_block"
            elif b["delta"] < 0:
                tag = "bad_block"
        rows.append(
            {
                "lab": h["lab"],
                "sym": h["sym"],
                "base_reason": h.get("base_reason"),
                "base_pnl": h.get("base_pnl"),
                "screen_tag": h.get("tag"),
                "fire_hold_m": h.get("fire_hold_m"),
                "block_delta": delta,
                "block_group": tag,
                **feats,
            }
        )
        print(
            f"{h['lab']} {h['sym']:10} d1={feats['dump1']} d3={feats['dump3']} "
            f"d5={feats['dump5']} peak={feats['peak_fav_pct']:.2f}% "
            f"ease3={feats['after3']['max_ease_pp']:.1f}pp@{feats['after3']['ease_hold']} "
            f"u2={feats['under2_after3']} h60={feats['max_adv_h60_pct']:.1f}% "
            f"base={h.get('base_reason')} Δ={delta}",
            flush=True,
        )

    # separator scan: features that split good_block vs bad_block when both have dump5
    goods = [r for r in rows if r.get("block_group") == "good_block"]
    bads = [r for r in rows if r.get("block_group") == "bad_block"]
    seed_row = next(r for r in rows if r["sym"] == "AIXBT" and r["lab"] == "jan25")

    def rng(xs, key):
        vs = [x[key] for x in xs if x.get(key) is not None]
        if not vs:
            return None
        return {"min": min(vs), "max": max(vs), "n": len(vs)}

    keys = [
        "peak_fav_pct",
        "dump1",
        "dump3",
        "dump5",
        "mins_dump1_to5",
        "max_adv_h60_pct",
        "max_adv_h90_pct",
        "max_streak3",
        "red_bars_before5",
    ]
    sep = {}
    for k in keys:
        sep[k] = {"good": rng(goods, k), "bad": rng(bads, k), "seed": seed_row.get(k)}
    # nested ease
    sep["ease3_pp"] = {
        "good": rng(
            [{"ease3_pp": g["after3"]["max_ease_pp"]} for g in goods], "ease3_pp"
        ),
        "bad": rng(
            [{"ease3_pp": g["after3"]["max_ease_pp"]} for g in bads], "ease3_pp"
        ),
        "seed": seed_row["after3"]["max_ease_pp"],
    }
    sep["under2_after3"] = {
        "good": [g["sym"] for g in goods if g["under2_after3"]],
        "bad": [g["sym"] for g in bads if g["under2_after3"]],
        "seed": seed_row["under2_after3"],
    }

    # missed notes relative to prior rules
    missed = [
        "peak_fav on 1m-open entry ≈0.51% (diag fill said 0.485%) → 0.5%硬帽会漏种子，须≥0.6%或按成交价",
        "seed hold88 close_adv≈4.98% → 5.0%硬帽边缘，用4.9%更稳",
        "seed: dump1@8 → dump3@15 → ease到~1%@70（ease3≈2pp+）→ 再破~5%@88/92 → SL@105",
        "seed under2_after3=True（摸3%后曾回到&lt;2%）；PUMP good 却 under2=False（单边磨）——强制ease会丢掉PUMP类",
        "bad RVN/MRVL: dump后几乎不ease，直冲5%，基线却是major_flat小亏——像假砸",
        "PENGU peak_fav已&gt;0.5%且reclaim——峰帽/收复本应排除（loose才进）",
        "先前loose用「基线亏了=救到」；真口径是拦≥不拦——major_flat小亏早平会大误杀",
        "seed_ease2 只留AIXBT（n=1）&lt;过门5笔；seed_strict n=4 含SNDK误杀",
        "未查：资金费/整点major_flat窗口、相对BTC、影线MAE vs 收盘adv 分叉",
    ]

    out = {
        "note": "2026-10-23 AIXBT shape audit: seed path + dump>=5 hits vs block11 good/bad",
        "seed": seed_row,
        "n_rows": len(rows),
        "n_good_block": len(goods),
        "n_bad_block": len(bads),
        "separators": sep,
        "missed_or_gaps": missed,
        "rows": rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("--- separators ---", flush=True)
    print(json.dumps(sep, ensure_ascii=False, indent=2), flush=True)
    print("--- missed ---", flush=True)
    for m in missed:
        print("-", m, flush=True)
    print("->", OUT, flush=True)


if __name__ == "__main__":
    main()
