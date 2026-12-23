# -*- coding: utf-8 -*-
"""What would path_quality return first on AAVE path (all special exits on)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
MIN = 60_000
HOUR = 3_600_000


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def main() -> None:
    FLOW = ROOT / "runs" / "bt_flows"
    t = next(
        x
        for x in json.loads(
            (FLOW / "F_trades_A_bj01_sm_slv06_aave_jan25.json").read_text(
                encoding="utf-8"
            )
        )
        if x["inst"] == "AAVE-USDT-SWAP"
        and x["entry_bj"] == "2025-01-20 01:00:00"
        and x["side"] == "long"
    )
    entry = float(t["entry_px"])
    et = float(t["entry_ts"])
    xt = float(t["exit_ts"])
    if et < 1e12:
        et *= 1000.0
        xt *= 1000.0
    em = int(et) // MIN * MIN
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by = {}
    href = (em // HOUR) * HOUR
    while href <= (int(xt) // HOUR) * HOUR:
        for r in ib._hour_rows("AAVE-USDT-SWAP", "1m", int(href), fetch=True) or []:
            by[int(float(r[0]))] = tuple(float(x) for x in r[1:5])
        href += HOUR

    # Minimal: find first bar where ANY of these fire (order like BT pending apply)
    # Just report when aave would fire AND whether shallow/ct would fire earlier
    peak = mae = 0.0
    aave_soft_hold = None
    aave_soft_ok = False
    aave_dump = None
    aave_reclaim = False
    aave_dead = False
    soft_end = em + 120 * MIN
    first_hits = []
    tt = em
    while tt <= int(xt):
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        h, l, c = got[0], got[1], got[2] if False else got[1], got[2], got[3]
        # fix: got is o,h,l,c
        o, h, l, c = got
        fav = h / entry - 1.0
        adv = (entry - l) / entry
        rc = c / entry - 1.0
        peak = max(peak, fav)
        mae = max(mae, adv)
        hold_m = (tt - em) // MIN + 1

        # shallow_mae sm08L: peak<1% mae>=8% red
        if peak < 0.01 - 1e-15 and mae >= 0.08 - 1e-15 and rc < 0:
            first_hits.append(("shallow_mae", hold_m, bj(tt + 59999), round(rc * 100, 3), round(peak * 100, 3)))
            break

        if peak >= 0.03:
            aave_dead = True
        if aave_soft_hold is None and peak >= 0.01 and tt <= soft_end:
            aave_soft_hold = hold_m
            aave_soft_ok = aave_soft_hold >= 8
        if aave_dump is None and rc <= -0.01:
            aave_dump = tt
        if aave_dump and c >= entry:
            aave_reclaim = True
        if (
            not aave_dead
            and aave_soft_ok
            and aave_dump
            and not aave_reclaim
            and hold_m >= 240
            and peak < 0.03
            and rc <= -0.05
        ):
            first_hits.append(("aave_exit", hold_m, bj(tt + 59999), round(rc * 100, 3), round(peak * 100, 3)))
            break
        tt += MIN

    print("first_hits", first_hits)
    print("peak", round(peak * 100, 3), "mae", round(mae * 100, 3), "soft", aave_soft_hold, aave_soft_ok)


if __name__ == "__main__":
    main()
