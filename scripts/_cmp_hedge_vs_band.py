#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
import json
from pathlib import Path

FLOW = Path("runs/bt_flows")


def peak_end_from_daily(path: Path) -> dict | None:
    try:
        rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    except Exception:
        return None
    if not rows:
        return None
    keys = list(rows[0].keys())
    dayk, eqk, retk = keys[0], keys[2], keys[4]
    best = max(rows, key=lambda r: float(r[eqk] or 0))
    last = rows[-1]
    worst = min(rows, key=lambda r: float(r[retk] or 0))
    return {
        "n": len(rows),
        "first": rows[0][dayk],
        "last": last[dayk],
        "end_eq": float(last[eqk] or 0),
        "peak_eq": float(best[eqk] or 0),
        "peak_day": best[dayk],
        "worst_day": worst[dayk],
        "worst_ret": float(worst[retk] or 0),
    }


def main() -> None:
    # Finished JSON year runs
    pats = [
        "F_flip05_sl10_hedge_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_flip4_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_flip4_drc_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_flip4_ufl_drc_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_band_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_ch_rec_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_split_y2526_eq500_min100.json",
        "F_flip05_sl10_hedge_split_flat_y2526_eq500_min100.json",
    ]
    print("=== finished JSON (y2526) ===")
    rows = []
    for name in pats:
        p = FLOW / name
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        for r in d.get("results") or []:
            if r.get("error"):
                continue
            rows.append(
                (
                    float(r.get("equity_end") or 0),
                    r.get("max_dd"),
                    r.get("wr"),
                    r.get("variant"),
                    name.replace("F_flip05_sl10_", "")[:42],
                    bool(r.get("stopped_min_eq")),
                )
            )
    rows.sort(reverse=True)
    for eq, dd, wr, v, f, st in rows:
        print(f"eq={eq:8.1f} dd={dd} wr={wr} stop={st}  {v:<16} {f}")

    print("\n=== hedge05 vs band daily peaks (same-ish stacks) ===")
    # Representative dailies
    reps = [
        ("hedge05 plain", "F_flip05_sl10_hedge_y2526_eq500_min100_hedge05_y2526_daily.csv"),
        ("hedge05 flip4", "F_flip05_sl10_hedge_flip4_y2526_eq500_min100_hedge05_y2526_daily.csv"),
        ("hedge05 flip4+ufl", "F_flip05_sl10_hedge_flip4_ufl_drc_y2526_eq500_min100_hedge05_y2526_daily.csv"),
        ("band05_10", "F_flip05_sl10_hedge_band_y2526_eq500_min100_band05_10_y2526_daily.csv"),
        ("band05_15", "F_flip05_sl10_hedge_band_y2526_eq500_min100_band05_15_y2526_daily.csv"),
        ("band05_10_nr", "F_flip05_sl10_hedge_band_y2526_eq500_min100_band05_10_nr_y2526_daily.csv"),
        ("ch3 band+wt+both", "F_flip05_sl10_hedge_ch_rec_y2526_eq500_min100_ch3_y2526_daily.csv"),
        ("ch3_divx", "F_flip05_sl10_hedge_ch_rec_y2526_eq500_min100_ch3_divx_y2526_daily.csv"),
    ]
    for lab, name in reps:
        p = FLOW / name
        if not p.exists():
            print(f"{lab}: MISSING {name}")
            continue
        s = peak_end_from_daily(p)
        assert s
        print(
            f"{lab:18} days={s['n']:3} {s['first']}→{s['last']} "
            f"peak={s['peak_eq']:.0f}@{s['peak_day']} end={s['end_eq']:.1f} "
            f"worst={s['worst_ret']:+.1f}%@{s['worst_day']}"
        )

    print("\n=== txt one-liners ===")
    for p in sorted(FLOW.glob("F_flip05_sl10_hedge*_y2526*eq500*.txt")):
        t = p.read_text(encoding="utf-8", errors="replace").strip()
        if not t:
            continue
        print(f"-- {p.name}")
        for L in t.splitlines()[1:]:
            if L.strip():
                print(" ", L[:130])


if __name__ == "__main__":
    main()
