# -*- coding: utf-8 -*-
"""Diagnose thin-hit → reuse_first gap: hour0 vs others."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

LOG = Path(r"D:\okxuai\runs\live_board_D.log")


def ms(ts: str) -> int:
    hms, m = ts.split(",")
    hh, mm, ss = hms.split(" ")[1].split(":")
    return (int(hh) * 3600 + int(mm) * 60 + int(ss)) * 1000 + int(m)


def main() -> None:
    meta: dict[str, dict] = defaultdict(dict)
    events: list[tuple[str, str, str]] = []
    with LOG.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"(2026-10-\d\d) (\d\d):(\d\d):([\d,]+)", line)
            if not m:
                continue
            day, hh, mm = m.group(1), m.group(2), m.group(3)
            if mm == "59":
                target_h = f"{day}T{(int(hh) + 1) % 24:02d}"
                if "div_entry prestage" in line and "first_saved" in line:
                    km = re.search(r"kept=(\d+)", line)
                    if km:
                        meta[target_h]["first"] = int(km.group(1))
                if "BOARD thin div_entry reuse_first" in line:
                    km = re.search(r"kept=(\d+)", line)
                    if km:
                        meta[target_h]["reuse59"] = int(km.group(1))
                if "BOARD thin prep hour=" in line and "div_pre=" in line:
                    km = re.search(r"kept=(\d+)", line)
                    if km:
                        meta[target_h]["prep"] = int(km.group(1))
            if mm == "00" and (
                "BOARD thin pre hit" in line
                or "shared entry div_entry reuse_first" in line
            ):
                kind = "thin" if "thin pre hit" in line else "reuse"
                events.append((f"{day}T{hh}", line[:23], kind))

    gaps: dict[str, int] = {}
    i = 0
    while i < len(events) - 1:
        a, b = events[i], events[i + 1]
        if a[2] == "thin" and b[2] == "reuse" and a[0] == b[0]:
            gaps[a[0]] = ms(b[1]) - ms(a[1])
            i += 2
        else:
            i += 1

    print("hour | gap_ms | first | reuse59 | prep | note")
    for h in sorted(gaps):
        g = gaps[h]
        d = meta.get(h, {})
        if h.endswith("T00"):
            note = "h0_ignore_loose"
        elif g > 500:
            note = "SLOW"
        else:
            note = "fast"
        print(
            f"{h} | {g:5d} | {d.get('first', '?'):>5} | "
            f"{d.get('reuse59', '?'):>7} | {d.get('prep', '?'):>4} | {note}"
        )

    slow = [g for h, g in gaps.items() if g > 500 and not h.endswith("T00")]
    fast = [g for h, g in gaps.items() if g <= 500 and not h.endswith("T00")]
    h0 = [g for h, g in gaps.items() if h.endswith("T00")]
    print()
    print(
        f"summary non-h0 slow n={len(slow)} med≈{sorted(slow)[len(slow)//2] if slow else '-'} "
        f"fast n={len(fast)} h0 n={len(h0)} all_ms={h0}"
    )
    print(
        """
ROOT CAUSE (code):
  :00 shared entry calls _apply_first_div_entry_jobs AGAIN on thin jobs.
  Names that passed live div at :59 but were NOT in first.kept_keys
  hit _div_entry_blocked again.

  hour 0: skip_loose=True → skips _day_is_loose(); lookback uses disk → ~0ms
  hour 1-23: skip_loose=False → _day_is_loose() → _closed_1m_bar
             which fetch_tip_candles(1m,limit=3) for BTC/ETH/SOL
             (cache keyed by clock minute → :00 always cold) ≈ 2s
"""
    )


if __name__ == "__main__":
    main()
