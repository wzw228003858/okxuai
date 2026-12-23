# -*- coding: utf-8 -*-
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from okxuai.history import fetch_candles_after, load_stored_candles, save_stored_candles, merge_by_ts

BJ = timezone(timedelta(hours=8))
allb = load_stored_candles("CT-USDT-SWAP", "1m")
target = int(datetime(2026, 10, 15, 1, 0, tzinfo=BJ).timestamp() * 1000)
idxs = sorted(range(len(allb)), key=lambda i: abs(int(allb[i][0]) - target))[:8]
print("nearest:")
for i in idxs:
    b = allb[i]
    print(i, datetime.fromtimestamp(int(b[0]) / 1000, BJ), b[:6])

# gap fill from last bar before target if needed
before = [b for b in allb if int(b[0]) < target]
after = [b for b in allb if int(b[0]) >= target]
print("last before", datetime.fromtimestamp(int(before[-1][0]) / 1000, BJ) if before else None)
print("first after", datetime.fromtimestamp(int(after[0][0]) / 1000, BJ) if after else None)

if before and (target - int(before[-1][0]) > 120_000):
    print("gap-fill from", before[-1][0])
    gap = fetch_candles_after("CT-USDT-SWAP", "1m", after_ts_ms=int(before[-1][0]))
    print("fetched", len(gap))
    if gap:
        merged = merge_by_ts(allb, gap)
        save_stored_candles("CT-USDT-SWAP", "1m", merged)
        allb = merged

t0 = int(datetime(2026, 10, 15, 0, 0, tzinfo=BJ).timestamp() * 1000)
t1 = int(datetime(2026, 10, 15, 1, 40, tzinfo=BJ).timestamp() * 1000)
bars = [b for b in allb if t0 <= int(b[0]) <= t1]
print("window", len(bars))
entry = 0.4088
mfe = mae = 0.0
for b in bars:
    ts = int(b[0])
    o, h, l, c = map(float, b[1:5])
    tag = "H0" if ts < 1791997200000 else "H1"
    if tag == "H1":
        mfe = max(mfe, (h - entry) / entry)
        mae = min(mae, (l - entry) / entry)
    if tag == "H0" and ts < 1791996300000:
        continue
    print(
        tag,
        datetime.fromtimestamp(ts / 1000, BJ).strftime("%H:%M"),
        f"{o:.4f}/{h:.4f}/{l:.4f}/{c:.4f}",
        f"{(c - entry) / entry * 100:+.2f}%",
    )
print(f"MFE={mfe*100:.2f}% MAE={mae*100:.2f}%")

c = Counter(
    datetime.fromtimestamp(int(b[0]) / 1000, BJ).strftime("%H")
    for b in allb
    if datetime.fromtimestamp(int(b[0]) / 1000, BJ).date().isoformat() == "2026-10-15"
)
print("oct15 hours", sorted(c.items()))
