#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Why major-up block still loses on 2025-09-18."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000


def main() -> int:
    day = "2025-09-18"
    print("=== daily CSVs Sep18 ===")
    for f in sorted(FLOW.glob("F_sl10_fix_major_up_precise1m_eq500_last1y_*_daily.csv")):
        lab = f.name.split("last1y_")[-1].replace("_daily.csv", "")
        rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
        hit = [r for r in rows if r.get("日期") == day]
        if not hit:
            print(f"{lab:28} no row yet last={rows[-1]['日期'] if rows else '?'}")
            continue
        r = hit[0]
        print(
            f"{lab:28} pnl={float(r['当日盈亏']):+.1f} ent={r['当日开仓']} "
            f"tp={r['当日止盈']} sl={r['当日止损']} eod={r['日终持仓']}"
        )

    rows = json.loads((ROOT / "data" / "candles" / "BTC_USDT_SWAP_1H.json").read_text(encoding="utf-8"))
    t0 = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)
    day_rows = [r for r in rows if t0 <= int(r[0]) < t0 + 86_400_000]
    o0 = float(day_rows[0][1])
    print(f"\nBTC BJ day open={o0:.1f}")
    print(f"{'hour':6} {'open':>10} {'ret_vs_day%':>11} {'hit_1%':>6} {'hit_1.5%':>7}")
    first_1 = first_15 = None
    for r in day_rows:
        ts = int(r[0])
        o = float(r[1])
        # at hour open, causal px = hour open
        ret = o / o0 - 1.0
        h = datetime.fromtimestamp(ts / 1000, BJ).strftime("%H")
        h1 = ret > 0.01
        h15 = ret > 0.015
        if h1 and first_1 is None:
            first_1 = h
        if h15 and first_15 is None:
            first_15 = h
        print(f"{h:6} {o:10.1f} {ret*100:11.2f} {str(h1):>6} {str(h15):>7}")
    print(f"first hour-open >1% = {first_1}, >1.5% = {first_15}")
    print(
        "\n问题: 日切后 :00 起 BTC 日开涨幅≈0，空仓照开；"
        "涨过阈值前已上车的空，后面 BTC 反弹照样亏。"
        "major_block 只能停后面的新空/平已有空，挡不住早盘先开后涨。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
