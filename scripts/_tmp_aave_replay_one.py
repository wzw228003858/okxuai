# -*- coding: utf-8 -*-
"""Replay AAVE 2025-01-20 path with BT aave_exit logic; see if fire."""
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
FLOW = ROOT / "runs" / "bt_flows"


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp()
        * 1000
    )


def main() -> None:
    trades = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_aave_jan25.json").read_text(encoding="utf-8")
    )
    t = next(
        x
        for x in trades
        if x["inst"] == "AAVE-USDT-SWAP"
        and x["entry_bj"] == "2025-01-20 01:00:00"
        and x["side"] == "long"
    )
    entry = float(t["entry_px"])
    et = float(t["entry_ts"])
    xt = float(t["exit_ts"])
    if et < 1e12:
        et *= 1000
        xt *= 1000
    em = int(et) // MIN * MIN
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by = {}
    href = (em // HOUR) * HOUR
    while href <= (int(xt) // HOUR) * HOUR:
        for r in ib._hour_rows("AAVE-USDT-SWAP", "1m", int(href), fetch=True) or []:
            by[int(float(r[0]))] = (
                float(r[1]),
                float(r[2]),
                float(r[3]),
                float(r[4]),
            )
        href += HOUR

    # BT logic copy
    aave_t0m = em
    aave_soft_end = aave_t0m + 120 * MIN
    aave_soft_hold_m = None
    aave_soft_ok = False
    aave_dump_ts = None
    aave_reclaim = False
    aave_dead = False
    peak = 0.0
    fire = None
    tt = em
    while tt <= int(xt):
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = h / entry - 1.0
        rc = c / entry - 1.0
        if fav > peak:
            peak = fav
        hold_m = (tt - aave_t0m) // MIN + 1
        if peak >= 0.03 - 1e-15:
            aave_dead = True
        if (
            aave_soft_hold_m is None
            and peak >= 0.01 - 1e-15
            and tt <= aave_soft_end
        ):
            aave_soft_hold_m = hold_m
            if aave_soft_hold_m >= 8:
                aave_soft_ok = True
        if aave_dump_ts is None and rc <= -0.01 + 1e-15:
            aave_dump_ts = tt
        if aave_dump_ts is not None and c >= entry - 1e-15:
            aave_reclaim = True
        if (
            not aave_dead
            and aave_soft_ok
            and aave_dump_ts is not None
            and not aave_reclaim
            and hold_m >= 240
            and peak < 0.03 - 1e-15
            and rc <= -0.05 + 1e-15
            and rc < 0
        ):
            fire = (tt, hold_m, round(rc * 100, 3), round(peak * 100, 3))
            break
        tt += MIN

    print(
        "entry",
        entry,
        "soft_hold",
        aave_soft_hold_m,
        "soft_ok",
        aave_soft_ok,
        "dump",
        aave_dump_ts,
        "reclaim",
        aave_reclaim,
        "dead",
        aave_dead,
        "peak",
        round(peak * 100, 3),
    )
    print("fire", fire)
    if fire:
        print(
            "fire_bj",
            datetime.fromtimestamp((fire[0] + 59999) / 1000, tz=BJ).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        )


if __name__ == "__main__":
    main()
