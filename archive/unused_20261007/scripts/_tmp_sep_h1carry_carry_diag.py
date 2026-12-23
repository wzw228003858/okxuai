# -*- coding: utf-8 -*-
"""Sep26 h1carry blotter: overnight carry focus. Probe diag only."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
p = FLOW / "F_trades_A_bj01_head1_h1carry_sep26.json"
trades = json.loads(p.read_text(encoding="utf-8"))

by_rs: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
by_day: dict[str, dict] = defaultdict(
    lambda: {"n": 0, "pnl": 0.0, "carry": 0.0, "reasons": defaultdict(float)}
)
carry_rows = []
for t in trades:
    reason = str(t.get("reason") or "")
    side = str(t.get("side") or "")
    pnl = float(t.get("pnl") or 0)
    day = str(t.get("day") or "")
    by_rs[f"{reason}|{side}"]["n"] += 1
    by_rs[f"{reason}|{side}"]["pnl"] += pnl
    d = by_day[day]
    d["n"] += 1
    d["pnl"] += pnl
    d["reasons"][reason] += pnl
    if reason == "bj_carry_1h_flat":
        d["carry"] += pnl
        carry_rows.append(t)

print("n", len(trades), "sum_pnl", round(sum(float(t.get("pnl") or 0) for t in trades), 1))
print("=== reason|side ===")
for k, v in sorted(by_rs.items(), key=lambda x: x[1]["pnl"]):
    print(f"{k:32} n={v['n']:3d} pnl={v['pnl']:+8.1f}")

print("=== worst days ===")
for day, v in sorted(by_day.items(), key=lambda x: x[1]["pnl"])[:12]:
    rs = ", ".join(
        f"{a}={b:+.1f}" for a, b in sorted(v["reasons"].items(), key=lambda x: x[1])[:6]
    )
    print(f"{day} n={v['n']} pnl={v['pnl']:+.1f} carry={v['carry']:+.1f}  {rs}")

print("=== all carry flats (worst first) ===")
for t in sorted(carry_rows, key=lambda x: float(x.get("pnl") or 0)):
    print(
        t.get("entry_bj"),
        "->",
        t.get("exit_bj"),
        t.get("inst"),
        t.get("side"),
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px_ret",
        t.get("px_ret"),
        "hold_h",
        t.get("hold_h"),
    )
print(
    "carry sum",
    round(sum(float(t.get("pnl") or 0) for t in carry_rows), 1),
    "n",
    len(carry_rows),
    "long_carry",
    round(
        sum(float(t.get("pnl") or 0) for t in carry_rows if t.get("side") == "long"),
        1,
    ),
    "short_carry",
    round(
        sum(float(t.get("pnl") or 0) for t in carry_rows if t.get("side") == "short"),
        1,
    ),
)

# overnight = exit on BJ day open hour (00:xx) after prior-day entry
print("=== overnight carry (entry day < exit day) ===")
ovn = []
for t in carry_rows:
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
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px_ret",
        t.get("px_ret"),
    )
print(
    "overnight carry sum",
    round(sum(float(t.get("pnl") or 0) for t in ovn), 1),
    "n",
    len(ovn),
)
