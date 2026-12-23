#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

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
DAY = "2025-09-14"
THR = 0.08


def hour_oc(maps, inst: str, ts: int) -> float | None:
    row = (maps.get(inst) or {}).get(ts)
    if not row:
        return None
    o, c = float(row[1]), float(row[4])
    if o <= 0:
        return None
    return c / o - 1.0


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps = sorted(
        {
            ts
            for ts in maps["BTC-USDT-SWAP"]
            if datetime.fromtimestamp(ts / 1000, tz=BJ).strftime("%Y-%m-%d") == DAY
            and datetime.fromtimestamp(ts / 1000, tz=BJ).minute == 0
        }
    )
    print(f"{DAY} hours={len(stamps)} thr={THR}")
    print(f"{'bj':>5} {'flow':>5} {'top5':>5} {'t1%':>7} {'t5%':>7} note")
    n_flow = n_top = n_ok = 0
    for ts in stamps:
        dt = datetime.fromtimestamp(ts / 1000, tz=BJ)
        prev = ts - bt.HOUR_MS
        br = hour_oc(maps, "BTC-USDT-SWAP", prev)
        er = hour_oc(maps, "ETH-USDT-SWAP", prev)
        flow = (br is not None and br < 0) or (er is not None and er < 0)
        rets: dict[str, float] = {}
        ref = ts - bt.DAY_MS
        for inst, m in maps.items():
            row = m.get(ts)
            row0 = m.get(ref)
            if not row or not row0:
                continue
            try:
                o = float(row[1])
                o0 = float(row0[1])
                if o0 > 0 and o > 0:
                    rets[inst] = o / o0 - 1.0
            except Exception:
                pass
        ordered = sorted(rets.items(), key=lambda x: x[1])
        top5 = ordered[:5]
        t1 = top5[0][1] * 100 if top5 else 0.0
        t5 = top5[4][1] * 100 if len(top5) >= 5 else 0.0
        top5ok = len(top5) == 5 and all(r <= -THR for _, r in top5)
        if not flow:
            note = "block hour_flow"
            n_flow += 1
        elif not top5ok:
            note = "block require_top5_all_abs08"
            n_top += 1
        else:
            note = "ALLOW (later worsen/up24/vol may cut fills)"
            n_ok += 1
        print(f"{dt.hour:02d}:00 {'Y' if flow else 'N':>5} {'Y' if top5ok else 'N':>5} {t1:6.1f} {t5:6.1f} {note}")
    print(f"summary block_flow={n_flow} block_top5={n_top} allow={n_ok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
