# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles

bj = timezone(timedelta(hours=8))
entry = 0.03238
t0 = 1792170000000
raw = load_stored_candles("AKE-USDT-SWAP", "1m") or []
bars = []
for r in raw:
    ts = int(float(r[0]))
    if t0 - 1000 <= ts < t0 + 31 * 60_000:
        bars.append((ts, float(r[2]), float(r[3]), float(r[4])))
bars.sort()
mfe = mae = 0.0
print("n", len(bars))
for ts, h, l, c in bars:
    hold = int((ts - t0) / 60_000)
    if hold < 0:
        continue
    mfe = max(mfe, (h - entry) / entry)
    mae = max(mae, (entry - l) / entry)
    rc = (c - entry) / entry
    if hold <= 20 or hold % 5 == 0:
        print(f"{hold:3d} c {rc*100:+6.2f}% mfe {mfe*100:5.2f}% mae {mae*100:5.2f}%")
