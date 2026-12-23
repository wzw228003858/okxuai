# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone
import json

BJ = timezone(timedelta(hours=8))
bars = json.load(open(r"D:\okxuai\data\candles\CT_USDT_SWAP_1m.json", encoding="utf-8"))
entry = 0.40885
t0 = int(datetime(2026, 10, 15, 1, 0, tzinfo=BJ).timestamp() * 1000)
N = 30
peak = mae = 0.0
nr = st = 0
closes: list[float] = []
for b in bars:
    t = int(float(b[0]))
    if t < t0:
        continue
    if t >= t0 + 120 * 60000:
        break
    h, l, c = float(b[2]), float(b[3]), float(b[4])
    peak = max(peak, (h - entry) / entry)
    mae = max(mae, (entry - l) / entry)
    rc = (c - entry) / entry
    nr = 0 if c >= entry - 1e-15 else nr + 1
    st = st + 1 if (peak < 0.01 and rc <= -0.01) else 0
    closes.append(c)
    hold = (t - t0) // 60000
    if len(closes) < N:
        continue
    w = closes[-N:]
    downs = sum(1 for i in range(1, N) if w[i] < w[i - 1] - 1e-15)
    net = (w[0] - w[-1]) / w[0]
    ok = (
        peak < 0.01
        and nr >= N
        and st >= N
        and mae >= 0.03
        and rc <= -0.03
        and hold >= N
        and downs >= 15
        and net >= 0.01
        and rc < 0
    )
    if ok:
        bj = datetime.fromtimestamp(t / 1000, BJ).strftime("%H:%M")
        print(
            "FIRE",
            bj,
            "hold",
            hold,
            "rc%",
            round(rc * 100, 2),
            "mae%",
            round(mae * 100, 2),
            "downs",
            downs,
            "net%",
            round(net * 100, 2),
            "mgn5x%",
            round(rc * 5 * 100, 1),
        )
        break
else:
    print("NO FIRE")
