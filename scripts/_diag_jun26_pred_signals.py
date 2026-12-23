#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Causal morning features vs Jun26 daily PnL (cs2_mfb10)."""
from __future__ import annotations

import csv
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402

BJ = timezone(timedelta(hours=8))


def bars_day(m, day: str):
    out = []
    for ts, row in m.items():
        ts = int(ts)
        dt = datetime.fromtimestamp(ts / 1000, tz=BJ)
        if dt.strftime("%Y-%m-%d") != day:
            continue
        out.append((ts, dt.hour, float(row[1]), float(row[2]), float(row[3]), float(row[4])))
    out.sort()
    return out


def prior_close(m, day: str):
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    prev = (d0 - timedelta(days=1)).strftime("%Y-%m-%d")
    b = bars_day(m, prev)
    return b[-1][5] if b else None


def feat(btc, eth, day: str):
    bb = bars_day(btc, day)
    ee = bars_day(eth, day)
    if not bb:
        return None
    o = bb[0][2]
    pc = prior_close(btc, day)
    pe = prior_close(eth, day)
    gap_b = (o / pc - 1) * 100 if pc else None
    gap_e = (ee[0][2] / pe - 1) * 100 if pe and ee else None
    wd = datetime.strptime(day, "%Y-%m-%d").weekday()
    r1 = (bb[0][5] / o - 1) * 100
    r4 = (bb[3][5] / o - 1) * 100 if len(bb) > 3 else None
    close = (bb[-1][5] / o - 1) * 100
    return dict(wd=wd, gap_b=gap_b, gap_e=gap_e, r1=r1, r4=r4, close=close)


def main() -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    btc = maps["BTC-USDT-SWAP"]
    eth = maps["ETH-USDT-SWAP"]
    path = ROOT / (
        "runs/bt_flows/"
        "F_flip05_sl10_stars_jun26_s8_eq500_min100_a5g05_cs2_mfb10_jun26_daily.csv"
    )
    daily = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if not row or row[0].startswith("日期") or row[0] == "day":
                continue
            try:
                daily.append((row[0], float(row[3]), float(row[1])))
            except Exception:
                continue

    print("day wd gapBTC gapETH H1 H4 dayClose pnl")
    for day, pnl, _eq in daily:
        f = feat(btc, eth, day)
        if not f:
            continue
        print(
            f"{day} {f['wd']} {f['gap_b']:+.2f} {f['gap_e']:+.2f} "
            f"{f['r1']:+.2f} {f['r4']:+.2f} {f['close']:+.2f} pnl={pnl:+.1f}"
        )

    print("\nloss pnl<-40:")
    for day, pnl, _ in daily:
        if pnl < -40:
            f = feat(btc, eth, day)
            print(day, "gap", round(f["gap_b"], 2), "h1", round(f["r1"], 2), "h4", round(f["r4"], 2), "pnl", round(pnl, 1))

    print("\ngreen pnl>20:")
    for day, pnl, _ in daily:
        if pnl > 20:
            f = feat(btc, eth, day)
            print(day, "gap", round(f["gap_b"], 2), "h1", round(f["r1"], 2), "h4", round(f["r4"], 2), "pnl", round(pnl, 1))


if __name__ == "__main__":
    main()
