#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = __file__.replace("\\", "/").rsplit("/", 2)[0]
sys.path[:0] = [ROOT + "/scripts", ROOT + "/src"]
os.environ.setdefault("BT_INTRA_CASCADE", "1m")

from okxuai.history import fetch_history_candles  # noqa: E402
from bt_intrabar import IntraBarResolver, _first_clear_touch, BAR_MS  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> int:
    hour_ts = int(datetime(2026, 9, 14, 6, tzinfo=BJ).timestamp() * 1000)
    rows = fetch_history_candles(
        "RIVER-USDT-SWAP",
        "1m",
        after_ms=hour_ts,
        before_ms=hour_ts + 3_600_000,
        limit=120,
        max_pages=3,
        pause=0.05,
    )
    live_e, live_tp = 1.154, 1.119
    print(f"1m n={len(rows or [])} live_entry={live_e} live_tp={live_tp}")
    for r in rows or []:
        t = int(r[0])
        if t < hour_ts + 6 * 60_000 or t > hour_ts + 20 * 60_000:
            continue
        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        print(
            f"{datetime.fromtimestamp(t/1000, BJ):%H:%M} "
            f"o={o:.4f} h={h:.4f} l={l:.4f} c={c:.4f} "
            f"hit_liveTP={l <= live_tp}"
        )

    # BT refill entry candidates
    for label, entry, ets_min in [
        ("live_fill", 1.154, 6),
        ("board_last", 1.147, 6),
        ("hour_open", 1.186, 6),
        ("bt_guess_with_slip", 1.147 * 1.0008, 6),
    ]:
        ets = hour_ts + ets_min * 60_000 + 30_000
        tp = entry * 0.97
        hit = _first_clear_touch(
            rows,
            entry=entry,
            entry_ts=ets,
            tp=0.03,
            sl=0.10,
            on_dual="ambiguous",
            bar_ms=60_000,
            side="short",
            tp_on_close=False,
            tp_slip=0.0005,
            sl_slip=0.0005,
        )
        ht = ""
        if hit and not isinstance(hit[0], str):
            ht = datetime.fromtimestamp(hit[0] / 1000, BJ).strftime("%H:%M:%S")
        print(f"entry={label} px={entry:.6f} tp_trig={tp:.6f} first_hit={hit} @ {ht}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
