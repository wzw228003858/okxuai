# -*- coding: utf-8 -*-
"""Persist and describe today's AKE long stop."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import (  # noqa: E402
    load_stored_candles,
    okx_base_url,
    save_stored_candles,
)
import requests  # noqa: E402

bj = timezone(timedelta(hours=8))
ENTRY = 0.03238
T0 = 1792170000175
T1 = 1792182277069
SL = ENTRY * 0.9

url = f"{okx_base_url()}/api/v5/market/candles"
resp = requests.get(
    url,
    params={
        "instId": "AKE-USDT-SWAP",
        "bar": "1m",
        "before": "1792169940000",
        "after": "1792182400000",
        "limit": "300",
    },
    timeout=30,
)
resp.raise_for_status()
payload = resp.json()
if str(payload.get("code")) != "0":
    raise SystemExit(payload)
raw = list(reversed(payload.get("data") or []))
save_stored_candles("AKE-USDT-SWAP", "1m", raw)
print("saved", len(raw), "merged_n", len(load_stored_candles("AKE-USDT-SWAP", "1m")))

mae = mfe = 0.0
mae_t = mfe_t = None
green = red = 0
first_red = None
bars = []
for r in raw:
    ts = int(float(r[0]))
    if ts + 59_999 < T0 or ts > T1:
        continue
    h, l, c = float(r[2]), float(r[3]), float(r[4])
    fav = (h - ENTRY) / ENTRY
    adv = (ENTRY - l) / ENTRY
    rc = (c - ENTRY) / ENTRY
    if fav > mfe:
        mfe, mfe_t = fav, ts
    if adv > mae:
        mae, mae_t = adv, ts
    if rc > 0.001:
        green += 1
    elif rc < -0.001:
        red += 1
        if first_red is None:
            first_red = ts
    bars.append((ts, h, l, c, rc))

def bjts(ts):
    return datetime.fromtimestamp(ts / 1000, bj).strftime("%H:%M")

print(f"n={len(bars)} mfe={mfe*100:.2f}% @{bjts(mfe_t)} mae={mae*100:.2f}% @{bjts(mae_t)}")
print(f"green_close={green} red_close={red} first_red={bjts(first_red) if first_red else None}")
print(f"sl_px={SL:.5f} close_fill=0.0291")
print("15m closes:")
for ts, h, l, c, rc in bars:
    if (ts // 60_000) % 15 == 0:
        print(f"  {bjts(ts)} c={c:.5f} rc={rc*100:+.2f}% wick_adv={(ENTRY-l)/ENTRY*100:.2f}%")
# minute SL first touched
for ts, h, l, c, rc in bars:
    if l <= SL + 1e-12:
        print("first_sl_touch", bjts(ts), "low", l, "close", c)
        break
