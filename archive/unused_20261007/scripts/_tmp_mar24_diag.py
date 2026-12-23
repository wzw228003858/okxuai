#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

import retest_F_live_now as bt

BJ = timezone(timedelta(hours=8))
panel = bt.load_panel_wide()
maps = bt._maps(panel)
for inst in ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]:
    m = maps.get(inst) or {}
    if not m:
        print(inst, "MISSING")
        continue
    ts = sorted(m)
    print(
        inst,
        "n=",
        len(ts),
        "first",
        datetime.fromtimestamp(ts[0] / 1000, BJ),
        "last",
        datetime.fromtimestamp(ts[-1] / 1000, BJ),
    )
    mar = [
        t
        for t in ts
        if datetime.fromtimestamp(t / 1000, BJ).strftime("%Y-%m") == "2024-03"
    ]
    print(
        "  mar24 bars",
        len(mar),
        "first",
        datetime.fromtimestamp(mar[0] / 1000, BJ) if mar else None,
    )
