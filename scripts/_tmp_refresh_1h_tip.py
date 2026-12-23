# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from okxuai.history import ensure_candles, fetch_usdt_swap_instruments, local_usdt_swap_1h_insts

BJ = timezone(timedelta(hours=8))


def main() -> None:
    live = {str(x.get("instId")) for x in (fetch_usdt_swap_instruments() or []) if x.get("instId")}
    local = local_usdt_swap_1h_insts(min_bars=1)
    insts = sorted(live | local)
    print(f"insts={len(insts)} live={len(live)} local={len(local)}", flush=True)

    def one(inst: str):
        try:
            rows = ensure_candles(
                inst, "1H", limit=80, tip_limit=48, refresh_tip=True, min_bars=1, seed_months=0
            )
            ts = int(rows[-1][0]) if rows else 0
            return inst, True, ts, None
        except Exception as e:
            return inst, False, 0, str(e)[:160]

    ok = fail = 0
    oldest = None
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(one, i) for i in insts]
        for i, f in enumerate(as_completed(futs), 1):
            inst, good, ts, err = f.result()
            if good:
                ok += 1
            else:
                fail += 1
                if fail <= 8:
                    print("FAIL", inst, err, flush=True)
            if ts and (oldest is None or ts < oldest):
                oldest = ts
            if i % 80 == 0:
                print(f"progress {i}/{len(insts)} ok={ok} fail={fail}", flush=True)
    print(
        "done ok",
        ok,
        "fail",
        fail,
        "oldest_tip",
        datetime.fromtimestamp(oldest / 1000, tz=BJ) if oldest else None,
        flush=True,
    )


if __name__ == "__main__":
    main()
