# -*- coding: utf-8 -*-
"""Compact live D recon for BJ 2026-10-18 00:00–11:00 from local log."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

LOG = Path(r"D:\okxuai\runs\live_board_D.log")
DAY = "2026-10-18"

pat = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[(INFO|WARNING|ERROR)\]\s+(.*)$"
)
keep_prefix = (
    "LONG ",
    "SHORT ",
    "reduce ",
    "flatten ",
    "bj01 wave",
    "trail ",
    "trail_floor",
    "shallow_mae",
    "div_exit",
    "ct_shape",
    "fill slip",
    "shared entry plan",
    "size plan",
    "BJ carry",
    "loss-day",
    "next_same_hour",
    "wave full",
    "bj01_wave_done",
    "pending",
    "ERROR",
    "sl hit",
    "SL ",
    "OCO",
    "market close",
    "close ",
)

# also match if reason= in flatten already covered
skip_sub = (
    "shared board restored",
    "shared board sticky",
    "shared freeze synced",
    "shared board preinstall",
    "[BUG bj01_thin]",
    "div_entry use shared",
    "shared entry use account",
    "shared entry div_entry",
)

fills_by_h = defaultdict(list)
exits = []
waves = []
plans = []
warns = []

for line in LOG.open(encoding="utf-8", errors="replace"):
    if not line.startswith(DAY):
        continue
    hh = int(line[11:13])
    if hh >= 11:
        continue
    m = pat.match(line)
    if not m:
        continue
    t, ms, lvl, msg = m.group(1)[11:], m.group(2), m.group(3), m.group(4)
    if any(s in msg for s in skip_sub):
        continue
    if lvl != "INFO" and ("loss-day" in msg or "BJ carry" in msg or "ERROR" in lvl):
        warns.append(f"{t} {lvl} {msg[:180]}")
        continue
    if not any(msg.startswith(k) or k in msg for k in keep_prefix):
        continue
    # compress size plan / wave
    if msg.startswith("SHORT ") or msg.startswith("LONG "):
        fills_by_h[hh].append(f"{t} {msg.split(' cid=')[0]}")
    elif msg.startswith("reduce ") or msg.startswith("flatten "):
        exits.append(f"{t} {msg[:160]}")
    elif msg.startswith("bj01 wave"):
        waves.append(f"{t} {msg[:180]}")
    elif msg.startswith("shared entry plan") or msg.startswith("size plan"):
        plans.append(f"{t} {msg[:200]}")
    elif any(x in msg for x in ("trail", "shallow_mae", "div_exit", "ct_shape", "fill slip", "market close", "sl ")):
        exits.append(f"{t} {msg[:180]}")

print("=== warns / carry ===")
for w in warns[:40]:
    print(w)
print("=== waves (unique hour first) ===")
seen = set()
for w in waves:
    h = w[:2]
    if h in seen:
        continue
    # keep last pre-hour and :00 if any
    seen.add(h)
print("(all wave lines with picks/side)")
for w in waves:
    if "n_cap" in w:
        print(w)
print("=== fills by hour ===")
for h in sorted(fills_by_h):
    print(f"-- H{h}")
    for f in fills_by_h[h]:
        print(" ", f)
print("=== exits / trail / flatten ===")
for e in exits:
    print(e)
print("=== plans (first per hour) ===")
seen = set()
for p in plans:
    key = p[:2] + p[9:30]
    if p.startswith(p[:8]) and "shared entry plan" in p:
        h = p[:2]
        if h in seen:
            continue
        seen.add(h)
        print(p)
