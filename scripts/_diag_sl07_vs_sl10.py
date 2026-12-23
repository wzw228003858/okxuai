# -*- coding: utf-8 -*-
"""Why sleeve monthly SL 7% lost vs SL 10%. Reads saved daily CSVs only."""
from __future__ import annotations

import csv
import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
MONTHS = [
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26",
    "apr26", "may26", "jun26", "jul26", "aug26", "sep26",
]


def load(name: str) -> dict:
    return json.loads((FLOW / name).read_text(encoding="utf-8"))["by_month"]


def days(tag: str, lab: str) -> list[dict]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    a = load("F_probe_bj01_h60_sleeve06_sl07_monthly_oct25_sep26.json")
    b = load("F_probe_bj01_h60_sleeve06_monthly_oct25_sep26.json")
    print("month eq7 eq10 dEq sl7 sl10 dSl tr7 tr10 dTr ent7 ent10")
    tot = {k: 0 for k in ("sl7", "sl10", "tr7", "tr10", "ent7", "ent10")}
    for m in MONTHS:
        x, y = a[m], b[m]
        tot["sl7"] += x["n_sl"]
        tot["sl10"] += y["n_sl"]
        tot["tr7"] += x["n_trail"]
        tot["tr10"] += y["n_trail"]
        tot["ent7"] += x["n_enter"]
        tot["ent10"] += y["n_enter"]
        print(
            f"{m} {x['eq']:.1f} {y['eq']:.1f} {x['eq']-y['eq']:+.1f} "
            f"{x['n_sl']} {y['n_sl']} {x['n_sl']-y['n_sl']:+d} "
            f"{x['n_trail']} {y['n_trail']} {x['n_trail']-y['n_trail']:+d} "
            f"{x['n_enter']} {y['n_enter']}"
        )
    print("TOT", tot)

    sl_day_gap = 0.0
    other_gap = 0.0
    n_sl_days = 0
    worst = []
    for m in MONTHS:
        d7 = {r["日期"]: r for r in days("A_bj01_sm_slv06_sl07", m)}
        d10 = {r["日期"]: r for r in days("A_bj01_sm_slv06", m)}
        for day, r10 in d10.items():
            r7 = d7.get(day)
            if not r7:
                continue
            pnl7 = float(r7["当日盈亏"])
            pnl10 = float(r10["当日盈亏"])
            gap = pnl7 - pnl10
            sl7 = int(float(r7["当日止损"]))
            sl10 = int(float(r10["当日止损"]))
            if sl7 > sl10:
                sl_day_gap += gap
                n_sl_days += 1
            else:
                other_gap += gap
            worst.append((gap, m, day, sl7, sl10, int(float(r7["当日移动止损"])), int(float(r10["当日移动止损"])), pnl7, pnl10))
    worst.sort()
    print(f"pnl gap on days sl7>sl10: {sl_day_gap:.1f} n={n_sl_days}")
    print(f"pnl gap on other days: {other_gap:.1f}")
    print("worst days")
    for row in worst[:8]:
        print(row)


if __name__ == "__main__":
    main()
