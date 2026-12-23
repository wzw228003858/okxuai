# -*- coding: utf-8 -*-
"""AKE move in the 30 minutes before the 01:00 long."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles, okx_base_url, save_stored_candles  # noqa: E402

bj = timezone(timedelta(hours=8))
ENTRY = 0.03238
# 00:00 .. 01:00 BJ 2026-10-17
T_BEFORE = 1792166400000  # 00:00
T_ENTRY = 1792170000000  # 01:00

url = f"{okx_base_url()}/api/v5/market/candles"
resp = requests.get(
    url,
    params={
        "instId": "AKE-USDT-SWAP",
        "bar": "1m",
        "before": str(T_BEFORE - 60_000),
        "after": str(T_ENTRY + 60_000),
        "limit": "100",
    },
    timeout=30,
)
resp.raise_for_status()
payload = resp.json()
if str(payload.get("code")) != "0":
    raise SystemExit(payload)
raw = list(reversed(payload.get("data") or []))
save_stored_candles("AKE-USDT-SWAP", "1m", raw)

bars = []
for r in raw:
    ts = int(float(r[0]))
    if T_BEFORE <= ts < T_ENTRY:
        bars.append((ts, float(r[1]), float(r[2]), float(r[3]), float(r[4])))
bars.sort()


def hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, bj).strftime("%H:%M")


def ret(a: float, b: float) -> float:
    return (b - a) / a * 100


print("n", len(bars), hhmm(bars[0][0]), "->", hhmm(bars[-1][0]))
o0 = bars[0][1]
c_last = bars[-1][4]
lo = min(b[3] for b in bars)
hi = max(b[2] for b in bars)
print(f"00:00 open {o0:.5f}  00:59 close {c_last:.5f}  entry {ENTRY:.5f}")
print(f"hour0 open->entry {ret(o0, ENTRY):+.2f}%")
# last 30 min: bars with ts >= 00:30
b30 = [b for b in bars if b[0] >= T_ENTRY - 30 * 60_000]
b10 = [b for b in bars if b[0] >= T_ENTRY - 10 * 60_000]
b5 = [b for b in bars if b[0] >= T_ENTRY - 5 * 60_000]
for name, seg in (("30m", b30), ("10m", b10), ("5m", b5)):
    print(
        f"{name} {hhmm(seg[0][0])} open {seg[0][1]:.5f} -> entry {ret(seg[0][1], ENTRY):+.2f}% "
        f"low {min(x[3] for x in seg):.5f} high {max(x[2] for x in seg):.5f} "
        f"low->entry {ret(min(x[3] for x in seg), ENTRY):+.2f}%"
    )
print("path every 5m close vs entry")
for ts, o, h, l, c in bars:
    if (ts // 60_000) % 5 == 0:
        print(f"  {hhmm(ts)} c={c:.5f} vs_entry {ret(ENTRY, c):+.2f}%  bar {(c-o)/o*100:+.2f}%")
print("stored", len(load_stored_candles("AKE-USDT-SWAP", "1m")))
