#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""When do BTC+ETH both clear +1% day-open in early Jan26?"""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import json

BJ = timezone(timedelta(hours=8))
ROOT = Path(r"D:\okxuai\data\candles")


def both_thr(day: str, thr: float = 0.01) -> None:
    t0 = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)
    btc = [r for r in json.loads((ROOT / "BTC_USDT_SWAP_1H.json").read_text(encoding="utf-8")) if t0 <= int(r[0]) < t0 + 86400000]
    eth = [r for r in json.loads((ROOT / "ETH_USDT_SWAP_1H.json").read_text(encoding="utf-8")) if t0 <= int(r[0]) < t0 + 86400000]
    bo, eo = float(btc[0][1]), float(eth[0][1])
    first = None
    max_b = max_e = -1.0
    for br, er in zip(btc, eth):
        brt = float(br[1]) / bo - 1
        ert = float(er[1]) / eo - 1
        max_b, max_e = max(max_b, brt), max(max_e, ert)
        if first is None and brt >= thr and ert >= thr:
            first = datetime.fromtimestamp(int(br[0]) / 1000, BJ).strftime("%H:%M")
    # reclaim 0%
    first0 = None
    for br, er in zip(btc, eth):
        brt = float(br[1]) / bo - 1
        ert = float(er[1]) / eo - 1
        # either mode reclaim typically
        if first0 is None and (brt >= 0 or ert >= 0):
            # both above 0?
            if brt >= 0 and ert >= 0:
                first0 = datetime.fromtimestamp(int(br[0]) / 1000, BJ).strftime("%H:%M")
                break
    print(
        f"{day} max_open btc={max_b:+.2%} eth={max_e:+.2%} "
        f"both>=1%@{first or 'NEVER'} both>=0%@{first0 or 'NEVER'} "
        f"close btc={float(btc[-1][4])/bo-1:+.2%} eth={float(eth[-1][4])/eo-1:+.2%}"
    )


for d in [f"2026-01-0{i}" for i in range(1, 8)] + ["2026-01-14", "2026-01-18", "2026-01-21"]:
    both_thr(d)
