#!/usr/bin/env python3
"""Pull BTC/ETH/SOL 1s hour shards for the C 1s window, then rerun that book.

Majors are touched every poll. Alt 1s is still fetched on entry/mark, but each
full hour is now written under data/candles_1s so the next run reads disk.
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

sys.path[:0] = ["scripts", "src"]

import _overnight_ac_opt_loop as ovn
from bt_intrabar import load_1s_hour_shard, save_1s_hour_shard
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec
from okxuai.history import fetch_history_candles

BJ = timezone(timedelta(hours=8))
INSTS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")
HOUR = 3_600_000


def _hours() -> list[int]:
    start = datetime(2026, 6, 1, tzinfo=BJ) - timedelta(hours=6)
    end = datetime(2026, 9, 1, tzinfo=BJ) + timedelta(hours=6)
    t0 = int(start.timestamp() * 1000) // HOUR * HOUR
    t1 = int(end.timestamp() * 1000) // HOUR * HOUR
    return list(range(t0, t1, HOUR))


def _pull(inst: str, h0: int) -> str:
    got = load_1s_hour_shard(inst, h0)
    if got and len(got) >= 1800:
        return "disk"
    rows = fetch_history_candles(
        inst,
        "1s",
        after_ms=h0,
        before_ms=h0 + HOUR,
        limit=300,
        pause=0.0,
        max_pages=16,
        max_retries=4,
        timeout=15,
    )
    rows = [r for r in rows if h0 <= int(float(r[0])) < h0 + HOUR]
    if save_1s_hour_shard(inst, h0, rows):
        return "pulled"
    print(
        f"  [1s] thin {inst} {datetime.fromtimestamp(h0/1000, BJ):%m-%d %H} n={len(rows)}",
        flush=True,
    )
    return "thin"


def _prefetch() -> None:
    hours = _hours()
    tasks = [(inst, h0) for inst in INSTS for h0 in hours]
    print(f"prefetch inst=3 hours={len(hours)} tasks={len(tasks)} workers=8", flush=True)
    counts = {"disk": 0, "pulled": 0, "thin": 0}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_pull, inst, h0) for inst, h0 in tasks]
        for i, fut in enumerate(as_completed(futs), 1):
            counts[fut.result()] += 1
            if i == 8 or i % 80 == 0 or i == len(futs):
                el = max(1.0, time.time() - t0)
                print(
                    f"  [1s] {i}/{len(futs)} disk={counts['disk']} pulled={counts['pulled']} "
                    f"thin={counts['thin']} {i/el:.2f}/s",
                    flush=True,
                )
    print(
        f"PREFETCH DONE disk={counts['disk']} pulled={counts['pulled']} thin={counts['thin']}",
        flush=True,
    )


def _run_c() -> None:
    months = ["jun26", "jul26", "aug26"]
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_C), get_spec("1s"))
    print(
        "bar_ms",
        ov.get("majors_maps_bar_ms"),
        "policy",
        ov.get("major_up_policy"),
        flush=True,
    )
    jobs = [("C_1s", "C", lab, ov, "c_1s") for lab in months]
    wins = [ovn._win(j[2]) for j in jobs]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    print("jobs", len(jobs), "workers", 3, flush=True)
    out = []
    with ProcessPoolExecutor(max_workers=3, initializer=ovn._init, initargs=(keep, last)) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            print(
                "DONE",
                r.get("key"),
                r.get("equity_end"),
                r.get("delta_vs_ref"),
                r.get("error"),
                flush=True,
            )
    print("ALL", out, flush=True)


if __name__ == "__main__":
    t = time.time()
    _prefetch()
    print(f"prefetch_sec {time.time() - t:.0f}", flush=True)
    _run_c()
