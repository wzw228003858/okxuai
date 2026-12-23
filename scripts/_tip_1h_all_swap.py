#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tip-refresh all local USDT-SWAP 1H candles from OKX."""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import ensure_candles, ensure_missing_usdt_swap_1h  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> int:
    print("universe sync...", flush=True)
    sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=False)
    print(sync, flush=True)

    cdir = ROOT / "data" / "candles"
    insts: list[str] = []
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2])
        insts.append(f"{base}-USDT-SWAP")

    workers = 12
    print(f"tip 1H n={len(insts)} workers={workers}", flush=True)
    t0 = time.time()
    ok = fail = 0

    def one(inst: str) -> None:
        ensure_candles(inst, "1H", limit=55, tip_limit=48, refresh_tip=True)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(one, i): i for i in insts}
        done = 0
        for f in as_completed(futs):
            done += 1
            try:
                f.result()
                ok += 1
            except Exception as e:
                fail += 1
                if fail <= 8:
                    print(f"fail {futs[f]}: {e}", flush=True)
            if done % 50 == 0 or done == len(insts):
                print(
                    f"  {done}/{len(insts)} ok={ok} fail={fail} {time.time() - t0:.0f}s",
                    flush=True,
                )

    print(f"done tip sec={time.time() - t0:.1f} ok={ok} fail={fail}", flush=True)
    btc = cdir / "BTC_USDT_SWAP_1H.json"
    rows = json.loads(btc.read_text(encoding="utf-8"))
    if isinstance(rows, dict):
        rows = rows.get("candles") or rows.get("data") or []
    ts = int(rows[-1][0])
    print(f"BTC tip {datetime.fromtimestamp(ts / 1000, BJ)}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
