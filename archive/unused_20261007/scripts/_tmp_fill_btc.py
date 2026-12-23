#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-shot: backfill BTC-USDT-SWAP 1H to 2021 floor (local tip-only gap)."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)

from fill_candles_2021_now import coverage_ok, fill_one, load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
INST = "BTC-USDT-SWAP"


def _ts0(row) -> int:
    return int(float(row[0]))


def main() -> int:
    print("before", coverage_ok(INST, "1H", 0), flush=True)
    rows = load_stored_candles(INST, "1H") or []
    if rows:
        print(
            "n",
            len(rows),
            "first",
            datetime.fromtimestamp(_ts0(rows[0]) / 1000, BJ),
            flush=True,
        )
    print("filling BTC 1H from 2021...", flush=True)
    r = fill_one(INST, "1H", 0)
    print("result", r, flush=True)
    rows = load_stored_candles(INST, "1H") or []
    if rows:
        print(
            "after n",
            len(rows),
            "first",
            datetime.fromtimestamp(_ts0(rows[0]) / 1000, BJ),
            "last",
            datetime.fromtimestamp(_ts0(rows[-1]) / 1000, BJ),
            flush=True,
        )
        mar = [
            x
            for x in rows
            if datetime.fromtimestamp(_ts0(x) / 1000, BJ).strftime("%Y-%m") == "2024-03"
        ]
        print("mar24 bars", len(mar), flush=True)
    return 0 if r and "FAIL" not in str(r[2]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
