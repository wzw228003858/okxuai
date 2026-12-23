# -*- coding: utf-8 -*-
"""Sep26 flatloss/nocross blotter dig — remaining loss after kill carry."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
TAG = "A_bj01_h1_flatloss"
LAB = "sep26"
trades = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))

print("n", len(trades), "sum", round(sum(float(t.get("pnl") or 0) for t in trades), 1))
print("=== overnight exits (entry day < exit day) ===")
ovn = []
for t in trades:
    eb = str(t.get("entry_bj") or "")
    xb = str(t.get("exit_bj") or "")
    if len(eb) >= 10 and len(xb) >= 10 and eb[:10] < xb[:10]:
        ovn.append(t)
for t in sorted(ovn, key=lambda x: float(x.get("pnl") or 0)):
    print(
        t.get("entry_bj"),
        "->",
        t.get("exit_bj"),
        t.get("inst"),
        t.get("side"),
        t.get("reason"),
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px",
        round(float(t.get("px_ret") or 0), 4),
        "hold",
        t.get("hold_h"),
    )
print(
    "overnight n",
    len(ovn),
    "sum",
    round(sum(float(t.get("pnl") or 0) for t in ovn), 1),
    "pos",
    round(sum(float(t.get("pnl") or 0) for t in ovn if float(t.get("pnl") or 0) > 0), 1),
    "neg",
    round(sum(float(t.get("pnl") or 0) for t in ovn if float(t.get("pnl") or 0) < 0), 1),
)

print("=== worst 12 trades ===")
for t in sorted(trades, key=lambda x: float(x.get("pnl") or 0))[:12]:
    print(
        t.get("day"),
        t.get("entry_bj"),
        "->",
        t.get("exit_bj"),
        t.get("inst"),
        t.get("side"),
        t.get("reason"),
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px",
        round(float(t.get("px_ret") or 0), 4),
    )

# Sep16 detail
print("=== 2026-09-16 ===")
for t in trades:
    if str(t.get("day") or "") == "2026-09-16" or str(t.get("entry_bj") or "").startswith(
        "2026-09-15"
    ) or str(t.get("exit_bj") or "").startswith("2026-09-16"):
        if str(t.get("day") or "") == "2026-09-16" or (
            str(t.get("entry_bj") or "")[:10] <= "2026-09-16"
            and str(t.get("exit_bj") or "")[:10] >= "2026-09-16"
        ):
            print(
                t.get("entry_bj"),
                "->",
                t.get("exit_bj"),
                t.get("inst"),
                t.get("side"),
                t.get("reason"),
                "pnl",
                round(float(t.get("pnl") or 0), 1),
            )
