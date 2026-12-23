#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
entry = 0.2343219531250001  # live
bt_entry = 0.23249227
arm, gap = 0.03, 0.005

print("live entry", entry)
for peak, floor in [(0.0344, 0.22744), (0.0361, 0.22704)]:
    floor_ret = peak - gap
    expect = entry * (1 - floor_ret)
    print(
        f"  log peak={peak} floor_ret={floor_ret:.4f} "
        f"expect_px={expect:.5f} log_floor={floor} delta={expect-floor:+.5f}"
    )

rows = load_stored_candles("USELESS-USDT-SWAP", "1m") or []
t0 = int(datetime(2026, 9, 16, 23, 0, tzinfo=BJ).timestamp() * 1000)
t1 = int(datetime(2026, 9, 16, 23, 55, tzinfo=BJ).timestamp() * 1000)
xs = [r for r in rows if t0 <= int(r[0]) <= t1]
print("1m bars in hour", len(xs), "total_file", len(rows))


def walk(ent: float, label: str) -> None:
    armed = False
    peak = 0.0
    hit = None
    best_l = 1e9
    best_t = None
    for r in xs:
        ts = int(r[0])
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if l < best_l:
            best_l, best_t = l, ts
        fav = (ent - l) / ent
        if fav > peak:
            peak = fav
        if peak >= arm:
            armed = True
        if armed:
            floor_ret = max(0.0, peak - gap)
            floor_px = ent * (1.0 - floor_ret)
            # short: bounce up hits floor when high >= floor
            if h >= floor_px - 1e-12:
                hit = (
                    datetime.fromtimestamp(ts / 1000, BJ).strftime("%H:%M"),
                    round(peak, 4),
                    round(floor_px, 5),
                    round(h, 5),
                    round(l, 5),
                )
                break
    print(
        label,
        "armed",
        armed,
        "peak",
        round(peak, 4),
        "best_low",
        best_l,
        datetime.fromtimestamp(best_t / 1000, BJ).strftime("%H:%M") if best_t else None,
        "hit",
        hit,
    )


if xs:
    walk(entry, "live_entry")
    walk(bt_entry, "bt_entry")
else:
    print("NO 1m data — BT hour shadow likely never saw intrabar trail path")
