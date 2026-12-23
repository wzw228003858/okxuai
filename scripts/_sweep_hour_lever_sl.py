#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep board hours x leverage x SL; multiple calendar windows."""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

EQ0 = 500.0
FRAC = 0.95
FEE = 0.0005
OUT_DIR = ROOT / "runs" / "bt_flows"

# entry-hour sets (BJ). n_win = len(hours) for equity split
HOUR_SETS = [
    (0, 1),  # current live
    (8, 9),
    (12, 13),
    (16, 17),
    (20, 21),
    (0,),
    (1,),
    (8,),
    (12,),
    (16,),
    (20,),
]

LEVERS = [2.0, 3.0, 5.0]
SLS = [0.05, 0.08, 0.10, 0.12, 0.15]

# calendar slices: last-N days + a few fixed historical blocks
def make_windows(all_days: list[str]) -> list[tuple[str, set[str]]]:
    out = []
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "12m")):
        keep = set(all_days[-n:] if len(all_days) > n else all_days)
        out.append((lab, keep))
    # additional non-overlapping-ish blocks if enough history
    if len(all_days) >= 180:
        out.append(("mid90", set(all_days[-180:-90])))
    if len(all_days) >= 270:
        out.append(("old90", set(all_days[-270:-180])))
    if len(all_days) >= 360:
        out.append(("older90", set(all_days[-360:-270])))
    return out


def simulate(legs, *, eq0: float, lever: float, sl: float, n_win: int) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_sl = n_sess = wins = 0
    blew = False
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq <= 0:
            blew = True
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(max(1, n_win))
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", sl)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        n_sess += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100)
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    ret_pct = (eq - eq0) / eq0 * 100 if eq0 else 0
    growth = math.log(max(eq, 1.0) / eq0)
    score = growth / max(max_dd / 100.0, 0.05)
    return {
        "end": round(eq, 2),
        "ret": round(ret_pct, 2),
        "dd": round(max_dd, 2),
        "min": round(min_eq, 2),
        "sess": n_sess,
        "sl": n_sl,
        "winS": round(100 * wins / n_sess, 1) if n_sess else 0,
        "blew": blew,
        "score": round(score, 3),
    }


def hours_label(hours: tuple[int, ...]) -> str:
    return "H" + "+".join(f"{h:02d}" for h in hours)


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()

    # cache snaps per hour
    snap_cache = {}
    for h in sorted({hh for hs in HOUR_SETS for hh in hs}):
        print(f"  snaps H{h:02d}…", flush=True)
        snap_cache[h] = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)

    all_rows = []
    best_by_hours = []

    for hours in HOUR_SETS:
        n_win = len(hours)
        legs = []
        for h in hours:
            legs.extend(la.legs_topn_then_filter(snap_cache[h], h, 3, la.GATES))
        days = sorted({x["day"] for x in legs})
        if len(days) < 30:
            print(f"skip {hours_label(hours)} days={len(days)}", flush=True)
            continue
        windows = make_windows(days)
        print(
            f"\n=== {hours_label(hours)} n_win={n_win} legs={len(legs)} days={len(days)} "
            f"{days[0]}->{days[-1]} ===",
            flush=True,
        )

        local = []
        for lever in LEVERS:
            for sl in SLS:
                cell = {
                    "hours": hours_label(hours),
                    "hours_tuple": list(hours),
                    "n_win": n_win,
                    "lever": lever,
                    "sl_pct": int(sl * 100),
                    "windows": {},
                }
                for lab, keep in windows:
                    wlegs = [x for x in legs if x["day"] in keep]
                    cell["windows"][lab] = simulate(
                        wlegs, eq0=EQ0, lever=lever, sl=sl, n_win=n_win
                    )
                w = cell["windows"]
                # composite on 1m+3m+6m; penalize 12m wipe
                scores = [w[k]["score"] for k in ("1m", "3m", "6m") if k in w]
                if w["1m"]["end"] < 100 or w["3m"]["blew"]:
                    comp = -999.0
                else:
                    comp = sum(scores) / len(scores)
                    if w["12m"]["end"] < 100 or w["12m"]["blew"]:
                        comp -= 30
                    elif w["12m"]["ret"] > 0:
                        comp += min(w["12m"]["score"], 20) * 0.25
                # extra: average dd + mid/old blocks if present
                dds = [w[k]["dd"] for k in ("1m", "3m", "6m") if k in w]
                cell["avg_dd"] = round(sum(dds) / len(dds), 2) if dds else None
                cell["composite"] = round(comp, 3)
                # robustness across shifted 90d blocks
                block_ends = []
                for bk in ("3m", "mid90", "old90", "older90"):
                    if bk in w:
                        block_ends.append(w[bk]["end"])
                cell["block_ends"] = {k: w[k]["end"] for k in w if k.endswith("90") or k == "3m"}
                cell["blocks_positive"] = sum(1 for e in block_ends if e > EQ0)
                cell["blocks_n"] = len(block_ends)
                local.append(cell)
                all_rows.append(cell)

        local_sorted = sorted(local, key=lambda r: r["composite"], reverse=True)
        top = local_sorted[0]
        best_by_hours.append(top)
        w = top["windows"]
        print(
            f"  BEST {top['lever']:.0f}x SL{top['sl_pct']}% comp={top['composite']} "
            f"avgDD={top['avg_dd']} | "
            f"1m={w['1m']['end']}/{w['1m']['dd']}% "
            f"3m={w['3m']['end']}/{w['3m']['dd']}% "
            f"6m={w['6m']['end']}/{w['6m']['dd']}% "
            f"12m={w['12m']['end']}/{w['12m']['dd']}% "
            f"blocks+={top['blocks_positive']}/{top['blocks_n']}",
            flush=True,
        )
        # also print top3 for this hour set
        for i, r in enumerate(local_sorted[:3], 1):
            ww = r["windows"]
            print(
                f"    #{i} {r['lever']:.0f}x/{r['sl_pct']}% comp={r['composite']:.2f} "
                f"3m={ww['3m']['end']:.0f}/{ww['3m']['dd']}% "
                f"12m={ww['12m']['end']:.0f}/{ww['12m']['dd']}%",
                flush=True,
            )

    # global ranking
    ranked = sorted(all_rows, key=lambda r: r["composite"], reverse=True)
    print("\n=== GLOBAL TOP 15 (hours x lever x SL) ===", flush=True)
    print(
        f"{'rank':>4} {'hours':>8} {'lev':>3} {'SL':>3} {'comp':>7} {'avgDD':>6} "
        f"{'1m':>9} {'3m':>10} {'6m':>10} {'12m':>10} {'blk+':>5}",
        flush=True,
    )
    for i, r in enumerate(ranked[:15], 1):
        w = r["windows"]
        print(
            f"{i:4d} {r['hours']:>8} {r['lever']:3.0f} {r['sl_pct']:3d} "
            f"{r['composite']:7.2f} {r['avg_dd']:6.1f} "
            f"{w['1m']['end']:9.1f} {w['3m']['end']:10.1f} {w['6m']['end']:10.1f} "
            f"{w['12m']['end']:10.1f} {r['blocks_positive']:2d}/{r['blocks_n']}",
            flush=True,
        )

    print("\n=== BEST per hour-set ===", flush=True)
    for r in sorted(best_by_hours, key=lambda x: x["composite"], reverse=True):
        w = r["windows"]
        print(
            f"{r['hours']:>8} -> {r['lever']:.0f}x SL{r['sl_pct']}% "
            f"comp={r['composite']} avgDD={r['avg_dd']} "
            f"3m={w['3m']['end']}/{w['3m']['dd']}% 12m={w['12m']['end']}/{w['12m']['dd']}% "
            f"mid90={w.get('mid90',{}).get('end','-')} "
            f"old90={w.get('old90',{}).get('end','-')}",
            flush=True,
        )

    # write files
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = {
        "eq0": EQ0,
        "hour_sets": [list(h) for h in HOUR_SETS],
        "levers": LEVERS,
        "sls": [int(s * 100) for s in SLS],
        "best_per_hours": best_by_hours,
        "top15": ranked[:15],
        "n_rows": len(all_rows),
    }
    (OUT_DIR / "sweep_hour_lever_sl.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # flat csv
    flat = []
    for r in all_rows:
        row = {
            "hours": r["hours"],
            "lever": r["lever"],
            "sl_pct": r["sl_pct"],
            "composite": r["composite"],
            "avg_dd": r["avg_dd"],
            "blocks_positive": r["blocks_positive"],
            "blocks_n": r["blocks_n"],
        }
        for lab, m in r["windows"].items():
            row[f"{lab}_end"] = m["end"]
            row[f"{lab}_ret"] = m["ret"]
            row[f"{lab}_dd"] = m["dd"]
            row[f"{lab}_min"] = m["min"]
            row[f"{lab}_sl"] = m["sl"]
        flat.append(row)
    # union keys
    keys = []
    seen = set()
    for r in flat:
        for k in r:
            if k not in seen:
                seen.add(k)
                keys.append(k)
    with (OUT_DIR / "sweep_hour_lever_sl.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(flat)

    # readable txt
    lines = [
        "hours x lever x SL sweep (live parity sizing)",
        "blocks: 3m=last90, mid90, old90, older90 = shifted 90d windows",
        "",
        "=== BEST per open-hour set ===",
    ]
    for r in sorted(best_by_hours, key=lambda x: x["composite"], reverse=True):
        w = r["windows"]
        lines.append(
            f"{r['hours']:>8}  {r['lever']:.0f}x  SL{r['sl_pct']}%  "
            f"comp={r['composite']} avgDD={r['avg_dd']}  "
            f"1m={w['1m']['end']}/{w['1m']['dd']}%  "
            f"3m={w['3m']['end']}/{w['3m']['dd']}%  "
            f"6m={w['6m']['end']}/{w['6m']['dd']}%  "
            f"12m={w['12m']['end']}/{w['12m']['dd']}%  "
            f"blk+={r['blocks_positive']}/{r['blocks_n']}"
        )
        for bk in ("mid90", "old90", "older90"):
            if bk in w:
                lines.append(
                    f"         {bk}: end={w[bk]['end']} ret={w[bk]['ret']}% dd={w[bk]['dd']}%"
                )
    lines += ["", "=== GLOBAL TOP 15 ==="]
    for i, r in enumerate(ranked[:15], 1):
        w = r["windows"]
        lines.append(
            f"{i:2d}. {r['hours']} {r['lever']:.0f}x SL{r['sl_pct']}% "
            f"comp={r['composite']} avgDD={r['avg_dd']} "
            f"1m={w['1m']['end']} 3m={w['3m']['end']} 6m={w['6m']['end']} 12m={w['12m']['end']}"
        )
    txt = OUT_DIR / "sweep_hour_lever_sl_明细.txt"
    txt.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nwrote {OUT_DIR / 'sweep_hour_lever_sl.csv'}", flush=True)
    print(f"wrote {txt}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
