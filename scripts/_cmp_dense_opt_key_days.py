#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare key loss-day % across dense optimization variants."""
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DAYS = ["2025-09-15", "2025-09-18", "2025-09-24", "2025-09-27"]
LABELS = [
    "d0_base_dense",
    "a2_bjopen_day005_either",
    "e3_bj_sticky_day005_btc_sl2",
    "f1_bj_st_day01_sl1f",
    "f2_bj_st_day015_sl1f",
    "f4_bj_st_day01_sl1f_w",
    "f5_bj_st_day01_sl1f_wb",
    "f8_bj_st_day01_either_sl1f",
    "f9_bj_st_day015_either_sl1f_wb",
    "f10_llu_bj_st_day01_sl1f_wb",
    "f11_llb_bj_st_day01_sl1f_wb",
]


def pct_of(r: dict) -> float | None:
    k = list(r.keys())
    try:
        return float(r.get("当日收益率%") or r[k[4]])
    except Exception:
        return None


def mtm_of(r: dict) -> float | None:
    k = list(r.keys())
    try:
        return float(r.get("市值权益") or r[k[2]])
    except Exception:
        return None


def ent_sl(r: dict) -> str:
    k = list(r.keys())
    try:
        ent = int(float(r.get("当日开仓") or r[k[8]]))
        sl = int(float(r.get("当日止损") or r[k[10]]))
        return f"e{ent}/sl{sl}"
    except Exception:
        return ""


def main() -> None:
    print(f"{'label':<34} " + " ".join(f"{d[5:]:>9}" for d in DAYS) + f" {'last':>7} {'days':>4}")
    print("-" * 90)
    for lab in LABELS:
        fp = FLOW / f"F_sl10_dense_antisL_precise1m_eq500_last1y_{lab}_daily.csv"
        if not fp.exists() or fp.stat().st_size < 80:
            print(f"{lab:<34} (missing/empty)")
            continue
        rows = list(csv.DictReader(fp.open(encoding="utf-8-sig")))
        by = {list(r.values())[0]: r for r in rows}
        parts = []
        for d in DAYS:
            r = by.get(d)
            if not r:
                parts.append(f"{'--':>9}")
                continue
            p = pct_of(r)
            parts.append(f"{p:>9.1f}" if p is not None else f"{'--':>9}")
        last_mtm = mtm_of(rows[-1]) if rows else None
        print(
            f"{lab:<34} "
            + " ".join(parts)
            + f" {last_mtm:>7.0f}"
            + f" {len(rows):>4}"
        )
        # detail for 9/15 and 9/18
        for d in ("2025-09-15", "2025-09-18", "2025-09-24"):
            r = by.get(d)
            if r:
                print(f"    {d}: {ent_sl(r)} pct={pct_of(r)}")


if __name__ == "__main__":
    main()
