# -*- coding: utf-8 -*-
"""If no div_exit AND no peak_stall — only SL/trail."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles

BJ = timezone(timedelta(hours=8))
SL, ARM, GAP = 0.10, 0.03, 0.005

LEGS = [
    ("PIEVERSE-USDT-SWAP", 1767628800000, 0.85311605, 267.5472, 5.46),
    ("PUMP-USDT-SWAP", 1767628800000, 0.00234916, 267.5472, 5.48),
]


def bj(ms):
    return datetime.fromtimestamp(ms / 1000, tz=BJ).strftime("%m-%d %H:%M")


for inst, t0, ep, margin, lev in LEGS:
    raw = load_stored_candles(inst, "1m")
    bars = []
    for r in raw:
        ts = int(r[0])
        if t0 <= ts <= t0 + 72 * 3600_000:
            bars.append((ts, float(r[1]), float(r[2]), float(r[3]), float(r[4])))
    bars.sort()
    peak = ep
    armed = False
    floor = None
    hit = None
    for ts, o, h, l, c in bars:
        if h > peak:
            peak = h
        if peak / ep - 1 >= ARM:
            armed = True
            floor = peak * (1 - GAP)
        sl_px = ep * (1 - SL)
        if l <= sl_px:
            fill = min(o, sl_px) if o <= sl_px else sl_px
            hit = ("sl", ts, fill)
            break
        if armed and floor is not None and l <= floor:
            fill = min(o, floor) if o <= floor else floor
            hit = ("trail", ts, fill)
            break
    if hit is None:
        ts, o, h, l, c = bars[-1]
        hit = ("horizon", ts, c)
    reason, ts, px = hit
    ret = px / ep - 1
    # when first armed
    arm_ts = None
    peak2 = ep
    for ts2, o, h, l, c in bars:
        if h > peak2:
            peak2 = h
        if peak2 / ep - 1 >= ARM:
            arm_ts = ts2
            break
    print(
        f"{inst}: no-div+no-ps -> {reason} @{bj(ts)} ret={ret:+.2%} pnl≈{margin*lev*ret:+.1f} "
        f"arm@{(bj(arm_ts) if arm_ts else 'never')}"
    )
