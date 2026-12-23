#!/usr/bin/env python3
"""Find lowest equity points from live_board_crush.log."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "runs" / "live_board_crush.log"
pat = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*tick action=(\S+) session=(\S+) open=(\d+) eq=([0-9.]+)"
)

rows = []
for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines():
    m = pat.search(line)
    if not m:
        continue
    ts, action, sess, open_n, eq = m.groups()
    eqf = float(eq)
    if eqf <= 0:
        continue
    rows.append(
        {
            "ts": ts,
            "action": action,
            "session": sess,
            "open": int(open_n),
            "eq": eqf,
        }
    )

print("samples", len(rows))
if not rows:
    raise SystemExit(0)

rows_sorted = sorted(rows, key=lambda r: r["eq"])
print("\n=== TOP 15 LOWEST EQUITY TICKS ===")
for r in rows_sorted[:15]:
    print(
        f"{r['ts']}  eq={r['eq']:.4f}  action={r['action']}  "
        f"open={r['open']}  session={r['session']}"
    )

phases = [
    ("pre_deposit_~100U", lambda r: r["eq"] < 200 and r["ts"] < "2026-08-09 00:20:00"),
    ("H00_after_deposit_00:20-01:00", lambda r: "2026-08-09 00:20:00" <= r["ts"] < "2026-08-09 01:00:00"),
    ("H01_after_01:00", lambda r: r["ts"] >= "2026-08-09 01:00:00"),
    ("all_valid", lambda r: True),
]
print("\n=== PHASE MINIMA ===")
for name, fn in phases:
    sub = [r for r in rows if fn(r)]
    if not sub:
        print(name, "no data")
        continue
    m = min(sub, key=lambda r: r["eq"])
    mx = max(sub, key=lambda r: r["eq"])
    print(f"{name}:")
    print(
        f"  MIN {m['ts']} eq={m['eq']:.4f} action={m['action']} "
        f"open={m['open']} sess={m['session']}"
    )
    print(f"  MAX {mx['ts']} eq={mx['eq']:.4f} action={mx['action']} open={mx['open']}")
    print(f"  n={len(sub)} start_eq={sub[0]['eq']:.4f} end_eq={sub[-1]['eq']:.4f}")

print("\n=== LOCAL TROUGHS (local min, drawdown>=2U) ===")
troughs = []
for i, r in enumerate(rows):
    lo = max(0, i - 3)
    hi = min(len(rows), i + 4)
    window = rows[lo:hi]
    if r["eq"] != min(x["eq"] for x in window):
        continue
    peak = max(x["eq"] for x in rows[max(0, i - 10) : i + 1])
    dd = peak - r["eq"]
    if dd < 2:
        continue
    troughs.append((r, dd))

kept = []
for r, dd in troughs:
    if kept:
        prev_ts = datetime.strptime(kept[-1][0]["ts"], "%Y-%m-%d %H:%M:%S")
        cur_ts = datetime.strptime(r["ts"], "%Y-%m-%d %H:%M:%S")
        if abs((cur_ts - prev_ts).total_seconds()) < 90:
            if r["eq"] < kept[-1][0]["eq"]:
                kept[-1] = (r, dd)
            continue
    kept.append((r, dd))

for r, dd in kept:
    print(
        f"{r['ts']}  eq={r['eq']:.4f}  "
        f"(drawdown_about_{dd:.2f}U)  action={r['action']} open={r['open']}"
    )
