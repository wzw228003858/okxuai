# -*- coding: utf-8 -*-
"""Paginate CT 1m history for Oct15 00-02 and persist."""
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from okxuai.history import (
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
t0 = int(datetime(2026, 10, 14, 22, 0, tzinfo=BJ).timestamp() * 1000)
t1 = int(datetime(2026, 10, 15, 3, 0, tzinfo=BJ).timestamp() * 1000)
# fetch_history_candles(after_ms) pulls forward from after
rows = fetch_history_candles("CT-USDT-SWAP", "1m", after_ms=t0)
print("fetched", len(rows))
if rows:
    print(
        "range",
        datetime.fromtimestamp(int(rows[0][0]) / 1000, BJ),
        "->",
        datetime.fromtimestamp(int(rows[-1][0]) / 1000, BJ),
    )
stored = load_stored_candles("CT-USDT-SWAP", "1m")
merged = merge_by_ts(stored, rows)
save_stored_candles("CT-USDT-SWAP", "1m", merged)
print("disk", len(merged))

entry = 0.4088
bars = [b for b in merged if t0 <= int(b[0]) <= t1]
print("window bars", len(bars))
mfe = mae = 0.0
n_print = 0
for b in bars:
    ts = int(b[0])
    o, h, l, c = map(float, b[1:5])
    if ts < 1791997200000 - 15 * 60_000:
        continue
    if ts >= 1791997200000:
        mfe = max(mfe, (h - entry) / entry)
        mae = min(mae, (l - entry) / entry)
    if n_print < 50 or ts >= 1791997200000:
        print(
            datetime.fromtimestamp(ts / 1000, BJ).strftime("%m-%d %H:%M"),
            f"{o:.4f}/{h:.4f}/{l:.4f}/{c:.4f}",
            f"{(c-entry)/entry*100:+.2f}%",
        )
        n_print += 1
        if n_print > 80:
            break
print(f"MFE={mfe*100:.2f}% MAE={mae*100:.2f}% hold_to_close_px_ret=-3.42%")
# H0 structure
h0 = [b for b in merged if int(b[0]) == 1791993600000]
# use 1H from store
from okxuai.history import ensure_candles

h1s = ensure_candles("CT-USDT-SWAP", "1H", limit=50, refresh_tip=True)
for b in h1s:
    ts = int(b[0])
    if ts in (1791990000000, 1791993600000, 1791997200000):
        o, h, l, c = map(float, b[1:5])
        print(
            "1H",
            datetime.fromtimestamp(ts / 1000, BJ).strftime("%H:%M"),
            f"O={o} H={h} L={l} C={c}",
            f"body={(c-o)/o*100:.2f}%",
            f"close_loc={(c-l)/(h-l) if h>l else None:.3f}",
        )
