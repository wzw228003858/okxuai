#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A+B concurrent portfolio from existing month-end / daily artifacts.

A and B each seed 500, always both run. Report separate + combined equity.
Does not re-run A jun26 (reuse stars). B candidates reuse ovn CSVs/JSON.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
EQ0 = 500.0
OUT = FLOW / "F_flip05_sl10_AB_portfolio_s8_eq500.txt"
OUT_JSON = FLOW / "F_flip05_sl10_AB_portfolio_s8_eq500.json"

# A = current star stack
A_NAME = "A_a5g05_cs2_mfb10"
A_EQ = {
    "feb26": None,  # fill from daily if present
    "mar26": 548.65,
    "apr26": 545.6,
    "jun26": 152.84,
}
A_DAILY = {
    "feb26": FLOW
    / "F_flip05_sl10_stars_feb26_s8_eq500_min100_a5g05_cs2_mfb10_feb26_daily.csv",
    "mar26": FLOW
    / "F_flip05_sl10_stars_mar26_s8_eq500_min100_a5g05_cs2_mfb10_mar26_daily.csv",
    "apr26": FLOW
    / "F_flip05_sl10_stars_apr26_s8_eq500_min100_a5g05_cs2_mfb10_apr26_daily.csv",
    "jun26": FLOW
    / "F_flip05_sl10_stars_jun26_s8_eq500_min100_a5g05_cs2_mfb10_jun26_daily.csv",
}

# B candidates: (name, source label for display, eq by window from known runs)
# Prefer jdir thr03_flong; also milder contrasts from existing ovn.
B_CANDS: list[tuple[str, dict[str, float]]] = [
    (
        "B_thr03_flong",
        {"jun26": 708.3, "mar26": 323.9, "apr26": 356.0},
    ),
    (
        "B_thr04_flong",
        {"jun26": 669.1, "mar26": 374.6, "apr26": 390.3},
    ),
    (
        "B_thr02",
        {"jun26": 423.8, "mar26": 370.1, "apr26": 455.6},
    ),
    (
        "B_h1_1pct",
        {"jun26": 207.5, "mar26": 548.6, "apr26": 545.6},
    ),
    (
        "B_flong_dx03",
        {"jun26": 206.0, "mar26": 514.0, "apr26": 662.0},
    ),
]

MONTHS = ("feb26", "mar26", "apr26", "jun26")


def _end_from_daily(path: Path) -> float | None:
    if not path.exists():
        return None
    last = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if not row or row[0] in ("day", "日期") or str(row[0]).startswith("日期"):
                continue
            try:
                last = float(row[1])
            except Exception:
                continue
    return last


def main() -> None:
    # refresh A from dailies where present
    a_eq = dict(A_EQ)
    for m, p in A_DAILY.items():
        v = _end_from_daily(p)
        if v is not None:
            a_eq[m] = v

    lines: list[str] = []
    lines.append("A+B concurrent portfolio (each seed 500; always both on)")
    lines.append("parity: compound eq*0.95/8; full USDT-SWAP; reuse existing month ends")
    lines.append("")
    lines.append("## Prior scan: any B alone Jun↑ without hurting Mar/Apr?")
    lines.append(
        "- No ovn variant with Jun>=400 AND Mar>=450 AND Apr>=450."
    )
    lines.append(
        "- Hard Jun fix (thr03_flong Jun708) costs Mar~-225 / Apr~-190 vs A."
    )
    lines.append(
        "- Mild helpers (h1_1pct / flong_dx03): Jun +~50 only; Mar nearly flat."
    )
    lines.append("")

    lines.append(f"## A alone ({A_NAME})")
    lines.append(f"{'month':<8} {'eq':>8} {'pnl':>8}")
    for m in MONTHS:
        eq = a_eq.get(m)
        if eq is None:
            lines.append(f"{m:<8} {'(missing)':>8}")
            continue
        lines.append(f"{m:<8} {eq:8.1f} {eq - EQ0:+8.1f}")
    lines.append("")

    payload: dict = {"A": {"name": A_NAME, "eq": a_eq}, "portfolios": []}

    for b_name, b_eq in B_CANDS:
        lines.append(f"## {b_name} alone")
        lines.append(f"{'month':<8} {'eq':>8} {'pnl':>8}")
        for m in MONTHS:
            eq = b_eq.get(m)
            if eq is None:
                lines.append(f"{m:<8} {'(n/a)':>8}")
                continue
            lines.append(f"{m:<8} {eq:8.1f} {eq - EQ0:+8.1f}")
        lines.append("")
        lines.append(f"## Portfolio A + {b_name} (sum of two 500 books)")
        lines.append(
            f"{'month':<8} {'A':>8} {'B':>8} {'A+B':>8} {'vs 2xA':>10} {'vs 2xB':>10}"
        )
        port_row = {"B": b_name, "months": {}}
        for m in MONTHS:
            ae = a_eq.get(m)
            be = b_eq.get(m)
            if ae is None or be is None:
                lines.append(f"{m:<8} skip (missing leg)")
                continue
            tot = ae + be
            vs2a = tot - 2 * ae
            vs2b = tot - 2 * be
            lines.append(
                f"{m:<8} {ae:8.1f} {be:8.1f} {tot:8.1f} {vs2a:+10.1f} {vs2b:+10.1f}"
            )
            port_row["months"][m] = {
                "A": ae,
                "B": be,
                "sum": tot,
                "vs_2xA": vs2a,
                "vs_2xB": vs2b,
            }
        lines.append("")
        payload["portfolios"].append(port_row)

    lines.append("## Read")
    lines.append(
        "vs_2xA>0 means portfolio beat running two copies of A that month."
    )
    lines.append(
        "Goal shape: Jun vs_2xA >> 0; mar/apr vs_2xA near 0 (B not deep-red)."
    )
    text = "\n".join(lines) + "\n"
    OUT.write_text(text, encoding="utf-8")
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(text)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
