#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ.setdefault("BT_SKIP_TIP", "1")
os.environ.setdefault("BT_INTRA_CASCADE", "1")

from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> int:
    legs = [
        ("RIVER-USDT-SWAP", 1.2045468895078923, 1789293651922),
        ("ETHFI-USDT-SWAP", 0.6427, 1789311924620),
        ("BEAT-USDT-SWAP", 0.0837, 1789291542040),
    ]
    hour_ts = int(datetime(2026, 9, 14, 6, tzinfo=BJ).timestamp() * 1000)
    ib = IntraBarResolver(offline=False, keep_from_ms=hour_ts - 86_400_000, http_workers=1)
    ib.tp_on_close = False
    ib.tp_slip = 0.0005
    ib.sl_slip = 0.0005
    for inst, entry, ets in legs:
        rows = load_stored_candles(inst, "1H")
        row = next((r for r in rows if int(r[0]) == hour_ts), None)
        print(f"=== {inst} entry={entry} ===")
        for bar in ("30m", "15m", "5m", "1m"):
            p = ROOT / "data" / "candles" / f"{inst.replace('-', '_')}_{bar}.json"
            n = len(load_stored_candles(inst, bar)) if p.exists() else 0
            print(f"  local {bar}: exists={p.exists()} n={n}")
        hit = ib.first_touch(
            inst,
            hour_ts,
            entry=entry,
            entry_ts=ets,
            tp=0.03,
            sl=0.10,
            hour_row=row,
            side="short",
        )
        print(f"  first_touch={hit}")
        if hit:
            t, ret, reason, src = hit
            print(
                f"  -> {datetime.fromtimestamp(t / 1000, BJ):%H:%M:%S} "
                f"ret={ret:.4f} {reason} src={src}"
            )
        # TP trigger
        tp_px = entry * 0.97
        print(f"  tp_trig={tp_px:.6g} 1H={row[1:5] if row else None}")
        # walk 1m if any
        m1 = load_stored_candles(inst, "1m") if (ROOT / "data/candles" / f"{inst.replace('-', '_')}_1m.json").exists() else []
        if m1:
            for r in m1:
                t = int(r[0])
                if t < hour_ts or t >= hour_ts + 3_600_000:
                    continue
                if t < ets:
                    continue
                lo = float(r[3])
                if lo <= tp_px:
                    print(
                        f"  first 1m touch low {datetime.fromtimestamp(t/1000,BJ):%H:%M} "
                        f"ohlc={r[1:5]}"
                    )
                    break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
