#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize BJ-today D live opens/exits from live_board_D.log."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "runs" / "live_board_D.log"
BJ = timezone(timedelta(hours=8))
DAY = datetime.now(tz=BJ).strftime("%Y-%m-%d")


def main() -> int:
    if not LOG.is_file():
        print(f"missing {LOG}")
        return 1
    waves: list[str] = []
    plans: list[str] = []
    sizes: list[str] = []
    prot: list[tuple[str, str, str]] = []  # ts, inst, sz
    exits: list[str] = []
    entered: list[str] = []
    thin: list[str] = []
    with LOG.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line.startswith(DAY):
                continue
            ts = line[:23]
            if "bj01 wave " in line:
                waves.append(line.rstrip())
            elif "bj01 skip_mild_thin" in line or "shared entry plan" in line:
                thin.append(line.rstrip())
            elif "size plan session=" in line:
                sizes.append(line.rstrip())
            elif "protective TP/SL " in line:
                m = re.search(r"protective TP/SL (\S+) sz=([0-9.]+)", line)
                if m:
                    prot.append((ts, m.group(1), m.group(2)))
            elif "trail through floor" in line or "shallow_mae" in line or "div_exit" in line:
                exits.append(line.rstrip())
            elif "algo SL" in line or "SL filled" in line or "stop-loss" in line.lower():
                exits.append(line.rstrip())
            elif "market close" in line and "USDT-SWAP" in line:
                exits.append(line.rstrip())
            elif "action=entered" in line:
                entered.append(line.rstrip())

    print(f"day={DAY} log={LOG}")
    print("\n== waves / thin / shared ==")
    for ln in thin[-40:]:
        print(ln[:260])
    for ln in waves[-20:]:
        print(ln[:260])

    print("\n== size plans (first of each hour / sample) ==")
    seen_h = set()
    for ln in sizes:
        m = re.search(rf"session={DAY}_h(\d+)", ln)
        h = m.group(1) if m else "?"
        # keep one per hour per unique eq bucket roughly — print all unique hour first hits + any with pending
        key = (h, ln[ln.find("eq=") : ln.find("eq=") + 12] if "eq=" in ln else "")
        if key in seen_h and "pending=0" in ln:
            continue
        if h not in {x[0] for x in seen_h}:
            seen_h.add(key)
            print(ln[:320])
        elif "pending=" in ln and "pending=0" not in ln:
            # print remaining accounts' first size for that hour once each by free
            print(ln[:320])

    print("\n== protective opens (first SL attach = fill proxy) ==")
    by_h: dict[str, list] = defaultdict(list)
    for ts, inst, sz in prot:
        hh = ts[11:13]
        by_h[hh].append((ts, inst, sz))
    for hh in sorted(by_h):
        rows = by_h[hh]
        # unique insts in order
        seen = []
        for ts, inst, sz in rows:
            if inst not in seen:
                seen.append(inst)
        print(f"h{hh}: n_prot={len(rows)} insts={seen}")
        # show first attach per inst
        shown = set()
        for ts, inst, sz in rows:
            if inst in shown:
                continue
            shown.add(inst)
            print(f"  {ts} {inst} sz={sz}")

    print("\n== exits ==")
    for ln in exits[:80]:
        print(ln[:300])
    if len(exits) > 80:
        print(f"... +{len(exits)-80} more")

    print("\n== entered ticks (sample) ==")
    for ln in entered[:30]:
        print(ln[:220])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
