#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
tr = json.loads(
    Path("runs/bt_flows/_diag_flip_20250203_trades.json").read_text(encoding="utf-8")
)
tr = sorted(tr, key=lambda t: (t["exit_ts"], t["entry_ts"]))
print("n", len(tr))
sl_i = [i for i, t in enumerate(tr) if t["reason"] == "sl"]
print("sl_exit_indices", sl_i)
if sl_i:
    first_sl_ts = tr[sl_i[0]]["exit_ts"]
    n_after = sum(1 for t in tr if t["entry_ts"] > first_sl_ts)
    print(
        "entries_after_first_SL",
        n_after,
        "first_sl_exit",
        datetime.fromtimestamp(first_sl_ts / 1000, BJ),
    )
    for i in sl_i:
        t = tr[i]
        print(
            "  SL",
            datetime.fromtimestamp(t["exit_ts"] / 1000, BJ).strftime("%H:%M"),
            t["inst"],
            f"pnl={t['pnl']:+.1f}",
            f"eq={t['eq_after']:.0f}",
        )

bad = []
for t in tr:
    exp = t["margin"] * 5.0 * t["px_ret"]
    if t["reason"] != "sl" and abs(exp) > 1 and abs(t["pnl"] - exp) / abs(exp) > 0.25:
        bad.append((t["inst"], t["reason"], t["pnl"], round(exp, 2), t["px_ret"]))
print("pnl_mismatch_gt25pct", len(bad), bad[:5])
print("unique_inst", len({t["inst"] for t in tr}))


def hour(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, BJ).strftime("%H")


print("entries_by_hour", sorted(Counter(hour(t["entry_ts"]) for t in tr).items()))
print("exits_by_hour", sorted(Counter(hour(t["exit_ts"]) for t in tr).items()))

by: dict[str, list] = {}
for t in sorted(tr, key=lambda x: x["entry_ts"]):
    by.setdefault(t["inst"], []).append(t)
cool_viol = []
for inst, xs in by.items():
    for a, b in zip(xs, xs[1:]):
        gap_h = (b["entry_ts"] - a["exit_ts"]) / 3.6e6
        if a["reason"] == "trail" and gap_h < 3.9:
            cool_viol.append((inst, round(gap_h, 3), a["reason"]))
print("trail_cool_lt4h", len(cool_viol), cool_viol[:8])

print("eq_path_sample:")
for i, t in enumerate(tr):
    if i % 10 == 0 or i == len(tr) - 1:
        print(
            i,
            datetime.fromtimestamp(t["exit_ts"] / 1000, BJ).strftime("%H:%M"),
            t["inst"][:12],
            t["reason"],
            f"pnl={t['pnl']:+.0f}",
            f"eq={t['eq_after']:.0f}",
        )

# real BTC prior day ret
import sys

sys.path.insert(0, "scripts")
sys.path.insert(0, "src")
import retest_F_live_now as bt

panel = bt.load_panel_wide()
maps = bt._maps(panel)
btc = maps.get("BTC-USDT-SWAP") or {}


def o(ymd: str) -> float:
    dt = datetime.strptime(ymd, "%Y-%m-%d").replace(tzinfo=bt.BJ)
    ts = int(dt.timestamp() * 1000)
    row = btc.get(ts)
    return float(row[1]) if row else 0.0


o1, o2 = o("2025-02-01"), o("2025-02-02")
print(f"BTC day-open 02-01={o1} 02-02={o2} prior_ret={(o2/o1-1) if o1 else None}")
