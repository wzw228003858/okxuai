# -*- coding: utf-8 -*-
"""Replay h60 / shallow_mae gates on today's AKE long."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

bj = timezone(timedelta(hours=8))
ENTRY = 0.03238
T0 = 1792170000000
T1 = 1792182277069
BARS = 30
PEAK_CAP = 0.01
STUCK_RC = 0.01
CLOSE_RC = 0.03
MIN_MAE = 0.03
WIN_DOWN = 15
WIN_NET = 0.01
NET_LAST = 0.02
MAX_HOLD = 60 * 60_000

rows = []
for r in load_stored_candles("AKE-USDT-SWAP", "1m"):
    ts = int(float(r[0]))
    if T0 <= ts <= T1:
        rows.append((ts, float(r[2]), float(r[3]), float(r[4])))
rows.sort()

peak = mae = 0.0
close_hist: list[float] = []
touch_hist: list[float] = []
noreclaim = 0
ct_stuck = 0
first_fail = None


def bjts(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, bj).strftime("%H:%M")


def gates(ts: int, rc: float) -> dict:
    hold = ts - T0
    win = close_hist[-BARS:]
    downs = net = net_last = 0.0
    if len(win) >= BARS and win[0] > 0:
        downs = sum(1 for i in range(1, len(win)) if win[i] < win[i - 1] - 1e-15)
        net = (win[0] - win[-1]) / win[0]
        half = max(1, len(win) // 2)
        w = win[-half:]
        net_last = (w[0] - w[-1]) / w[0] if w[0] > 0 else 0.0
    tw = touch_hist[-BARS:]
    no_touch = bool(tw) and all(px < ENTRY - 1e-15 for px in tw)
    return {
        "hold_m": hold / 60_000,
        "peak_ok": peak < PEAK_CAP - 1e-15,
        "noreclaim": noreclaim >= BARS,
        "stuck": ct_stuck >= BARS,
        "mae_ok": mae >= MIN_MAE - 1e-15,
        "close_ok": rc <= -CLOSE_RC + 1e-15,
        "hold_ok": hold >= BARS * 60_000 - 1 and hold < MAX_HOLD,
        "downs": downs,
        "downs_ok": downs >= WIN_DOWN,
        "net": net,
        "net_ok": net >= WIN_NET - 1e-15,
        "net_last": net_last,
        "last_ok": net_last >= NET_LAST - 1e-15,
        "no_touch": no_touch,
        "rc": rc,
        "peak": peak,
        "mae": mae,
    }


for ts, h, l, c in rows:
    fav = (h - ENTRY) / ENTRY
    adv = (ENTRY - l) / ENTRY
    rc = (c - ENTRY) / ENTRY
    if fav > peak:
        peak = fav
    if adv > mae:
        mae = adv
    close_hist.append(c)
    touch_hist.append(h)
    if c >= ENTRY - 1e-15:
        noreclaim = 0
    else:
        noreclaim += 1
    if peak < PEAK_CAP - 1e-15 and rc <= -STUCK_RC + 1e-15:
        ct_stuck += 1
    else:
        ct_stuck = 0
    g = gates(ts, rc)
    keys = ("peak_ok", "noreclaim", "stuck", "mae_ok", "close_ok", "hold_ok", "downs_ok", "net_ok", "last_ok", "no_touch")
    ok = all(g[k] for k in keys)
    if ok and first_fail is None:
        print("FIRE", bjts(ts), {k: round(g[k], 4) if isinstance(g[k], float) else g[k] for k in ("peak", "mae", "rc", "downs", "net", "net_last")})
    if int(g["hold_m"]) in (30, 45, 59) and ts % 60_000 < 1000:
        bad = [k for k in keys if not g[k]]
        print(
            f"{bjts(ts)} hold={g['hold_m']:.0f} peak={g['peak']*100:.2f}% mae={g['mae']*100:.2f}% rc={g['rc']*100:.2f}% "
            f"downs={g['downs']:.0f} net={g['net']*100:.2f}% last={g['net_last']*100:.2f}% fail={bad or 'NONE'}"
        )

print("final peak", round(peak * 100, 2), "mae", round(mae * 100, 2))
print("fired", first_fail)
