#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily equity change from existing bt_flows session CSVs."""
from __future__ import annotations

import csv
import json
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "daily_equity_5x.csv"
OUT_TXT = FLOW / "daily_equity_5x.txt"
EQ0 = 500.0


def daily_from_sessions(lab: str) -> list[dict]:
    path = FLOW / f"flow_5x_{lab}_sessions.csv"
    by_day: OrderedDict[str, dict] = OrderedDict()
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            day = r["day"]
            pnl = float(r["session_pnl"])
            eq_after = float(r["eq_after"])
            eq_before = float(r["eq_before"])
            if day not in by_day:
                by_day[day] = {
                    "window": lab,
                    "day": day,
                    "eq_open": eq_before,
                    "day_pnl": 0.0,
                    "eq_close": eq_after,
                    "n_sess": 0,
                    "n_sl": 0,
                }
            by_day[day]["day_pnl"] += pnl
            by_day[day]["eq_close"] = eq_after
            by_day[day]["n_sess"] += 1
            by_day[day]["n_sl"] += int(float(r["n_sl"]))
    rows = []
    for d in by_day.values():
        rows.append(
            {
                "window": d["window"],
                "day": d["day"],
                "eq_open": round(d["eq_open"], 2),
                "day_pnl": round(d["day_pnl"], 2),
                "eq_close": round(d["eq_close"], 2),
                "chg_pct": round(d["day_pnl"] / d["eq_open"] * 100, 2) if d["eq_open"] else 0,
                "n_sess": d["n_sess"],
                "n_sl": d["n_sl"],
            }
        )
    return rows


def main() -> int:
    all_rows: list[dict] = []
    lines: list[str] = []
    for lab in ("1m", "3m", "6m", "12m"):
        rows = daily_from_sessions(lab)
        all_rows.extend(rows)
        end = rows[-1]["eq_close"] if rows else EQ0
        pnl = end - EQ0
        lines.append("=" * 64)
        lines.append(
            f"{lab}  start={EQ0:.2f}  end={end:.2f}  pnl={pnl:.2f}  days={len(rows)}  "
            f"{rows[0]['day']}->{rows[-1]['day']}"
        )
        lines.append("=" * 64)
        lines.append(f"{'DAY':12s} {'EQ_OPEN':>12s} {'DAY_PNL':>12s} {'EQ_CLOSE':>12s} {'CHG%':>8s}  S SL")
        for r in rows:
            lines.append(
                f"{r['day']:12s} {r['eq_open']:12.2f} {r['day_pnl']:12.2f} "
                f"{r['eq_close']:12.2f} {r['chg_pct']:7.2f}%  {r['n_sess']} {r['n_sl']}"
            )
        lines.append("")

    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "window",
                "day",
                "eq_open",
                "day_pnl",
                "eq_close",
                "chg_pct",
                "n_sess",
                "n_sl",
            ],
        )
        w.writeheader()
        w.writerows(all_rows)

    OUT_TXT.write_text("\n".join(lines), encoding="utf-8")
    # also split per window csv
    for lab in ("1m", "3m", "6m", "12m"):
        sub = [r for r in all_rows if r["window"] == lab]
        p = FLOW / f"daily_equity_5x_{lab}.csv"
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(
                f,
                fieldnames=[
                    "day",
                    "eq_open",
                    "day_pnl",
                    "eq_close",
                    "chg_pct",
                    "n_sess",
                    "n_sl",
                ],
            )
            w.writeheader()
            for r in sub:
                w.writerow({k: r[k] for k in w.fieldnames})
        print(f"{lab}: {len(sub)} days -> {p.name}", flush=True)

    print(f"wrote {OUT}")
    print(f"wrote {OUT_TXT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
