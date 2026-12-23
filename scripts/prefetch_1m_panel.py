#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prefetch 1m for board-crush BT.

Default: last 30 days, only names that hit live-like Top3 after gates,
full 1m over that window (so any 24h hold is covered).
"""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from okxuai.history import (  # noqa: E402
    _session,
    fetch_history_candles,
    load_stored_candles,
    save_stored_candles,
)

# Last-month board names only (Top3 after gates). 0 days = full 1H panel.
# UNTIL_DAYS>0 drops the most recent N days (e.g. DAYS=90 UNTIL=30 → months −3..−1).
DAYS = float(os.getenv("PREFETCH_DAYS") or 30)
UNTIL_DAYS = float(os.getenv("PREFETCH_UNTIL_DAYS") or 0)
TAKE_N = int(os.getenv("PREFETCH_TAKE_N") or 3)
HOLD_H = int(os.getenv("PREFETCH_HOLD_H") or 24)
HTTP_N = int(os.getenv("PREFETCH_HTTP") or 32)
PAUSE = float(os.getenv("PREFETCH_PAUSE") or 0.0)
CHUNK_MS = int(os.getenv("PREFETCH_CHUNK_H") or 5) * bt.HOUR_MS
MIN_BARS_HOUR = 30
BOARD_ONLY = os.getenv("PREFETCH_BOARD_ONLY", "1") != "0"


def _covered_hours(rows: list, hours: set[int]) -> set[int]:
    if not rows or not hours:
        return set()
    cnt: dict[int, int] = defaultdict(int)
    for r in rows:
        try:
            ts = int(float(r[0]))
        except Exception:
            continue
        h = (ts // bt.HOUR_MS) * bt.HOUR_MS
        if h in hours:
            cnt[h] += 1
    return {h for h, n in cnt.items() if n >= MIN_BARS_HOUR}


def _cluster_ranges(hours: list[int]) -> list[tuple[int, int]]:
    if not hours:
        return []
    hours = sorted(set(hours))
    out: list[tuple[int, int]] = []
    a = b = hours[0]
    for h in hours[1:]:
        if h == b + bt.HOUR_MS:
            b = h
            continue
        out.append((a, b + bt.HOUR_MS))
        a = b = h
    out.append((a, b + bt.HOUR_MS))
    split: list[tuple[int, int]] = []
    for t0, t1 in out:
        t = t0
        while t < t1:
            u = min(t1, t + CHUNK_MS)
            split.append((t, u))
            t = u
    return split


def _needed_hours(maps: dict, stamps: list[int]) -> dict[str, set[int]]:
    vol_idx = bt.build_vol_prefix(maps)
    names: dict[str, int] = defaultdict(int)
    hold = max(1, HOLD_H)
    take = max(1, TAKE_N)
    n = len(stamps)
    t_mark = time.time()
    for i, ts in enumerate(stamps, 1):
        board = bt.board_open24(maps, ts, vol_idx=vol_idx)
        rets = board.get("rets") or {}
        if len(rets) < 8:
            continue
        vals = list(rets.values())
        if max(vals) - min(vals) < bt.GATES["min_disp"]:
            continue
        picked = 0
        for inst, rr in sorted(rets.items(), key=lambda x: x[1]):
            ar = abs(rr)
            if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
                continue
            names[inst] += 1
            picked += 1
            if picked >= take:
                break
        if i == 1 or i % 4000 == 0 or i == n:
            print(
                f"  need-scan {i}/{n} names={len(names)} "
                f"{time.time() - t_mark:.1f}s",
                flush=True,
            )
    ranked = sorted(names.items(), key=lambda x: -x[1])
    print(f"board names={len(ranked)} take={take} days={DAYS:.0f}", flush=True)
    for inst, h in ranked:
        print(f"  {h:4d}h  {inst}", flush=True)
    hour_set: set[int] = set(int(t) for t in stamps)
    if stamps:
        last = int(stamps[-1])
        for k in range(1, hold):
            hour_set.add(last + k * bt.HOUR_MS)
    if BOARD_ONLY:
        return {inst: set(hour_set) for inst, _ in ranked}
    need: dict[str, set[int]] = defaultdict(set)
    name_set = set(names)
    for ts in stamps:
        board = bt.board_open24(maps, ts, vol_idx=vol_idx)
        rets = board.get("rets") or {}
        picked = 0
        for inst, rr in sorted(rets.items(), key=lambda x: x[1]):
            if inst not in name_set:
                continue
            ar = abs(rr)
            if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
                continue
            for k in range(hold):
                need[inst].add(int(ts) + k * bt.HOUR_MS)
            picked += 1
            if picked >= take:
                break
    return need


def _fetch_range(
    sess,
    inst: str,
    t0: int,
    t1: int,
) -> tuple[str, int, int, list, str]:
    try:
        rows = fetch_history_candles(
            inst,
            "1m",
            after_ms=t0,
            before_ms=t1,
            limit=300,
            pause=PAUSE,
            max_retries=6,
            session=sess,
            timeout=30.0,
        )
        return inst, t0, t1, rows or [], ""
    except Exception as e:
        return inst, t0, t1, [], str(e)[:160]


def main() -> int:
    t0 = time.time()
    http_n = max(4, HTTP_N)
    print(
        f"prefetch 1m last-{DAYS:.0f}d"
        + (f" until-{UNTIL_DAYS:.0f}d" if UNTIL_DAYS > 0 else "")
        + f" board Top{TAKE_N} | http={http_n} pause={PAUSE} "
        f"chunk_h={CHUNK_MS // bt.HOUR_MS}",
        flush=True,
    )
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    if stamps and (DAYS > 0 or UNTIL_DAYS > 0):
        last = stamps[-1]
        lo = last - int(DAYS * bt.DAY_MS) if DAYS > 0 else stamps[0]
        hi = last - int(UNTIL_DAYS * bt.DAY_MS) if UNTIL_DAYS > 0 else last + 1
        stamps = [t for t in stamps if lo <= t < hi]
    print(f"panel insts={len(panel)} hours={len(stamps)} load_s={time.time() - t0:.1f}", flush=True)

    need = _needed_hours(maps, stamps)
    jobs: list[tuple[str, int, int]] = []
    miss_h = 0
    skip_h = 0
    for inst, hours in sorted(need.items()):
        stored = load_stored_candles(inst, "1m")
        have = _covered_hours(stored, hours)
        missing = [h for h in hours if h not in have]
        skip_h += len(hours) - len(missing)
        miss_h += len(missing)
        for a, b in _cluster_ranges(missing):
            jobs.append((inst, a, b))
    print(
        f"jobs={len(jobs)} workers={http_n} missing_hours={miss_h} "
        f"already={skip_h} insts={len(need)}",
        flush=True,
    )
    if not jobs:
        print("prefetch done (nothing missing)", flush=True)
        return 0

    sess = _session(pool=http_n)
    buckets: dict[str, dict[int, list]] = defaultdict(dict)
    pending = defaultdict(int)
    for inst, _a, _b in jobs:
        pending[inst] += 1
    saved = 0
    fail = 0
    bars_in = 0
    done = 0

    def flush_inst(inst: str) -> None:
        nonlocal saved
        by = buckets.get(inst)
        if not by:
            return
        merged = load_stored_candles(inst, "1m")
        have = {int(float(r[0])): r for r in merged}
        have.update(by)
        rows = [have[k] for k in sorted(have)]
        save_stored_candles(inst, "1m", rows)
        buckets[inst] = {}
        saved += 1

    BATCH = 4000
    with ThreadPoolExecutor(max_workers=http_n) as ex:
        for off in range(0, len(jobs), BATCH):
            chunk = jobs[off : off + BATCH]
            futs = [ex.submit(_fetch_range, sess, inst, a, b) for inst, a, b in chunk]
            for fut in as_completed(futs):
                inst, a, b, rows, err = fut.result()
                done += 1
                pending[inst] -= 1
                if err:
                    fail += 1
                else:
                    for r in rows:
                        try:
                            buckets[inst][int(float(r[0]))] = r
                        except Exception:
                            continue
                    bars_in += len(rows)
                if pending[inst] <= 0 or len(buckets.get(inst) or {}) >= 8000:
                    try:
                        flush_inst(inst)
                    except Exception as e:
                        fail += 1
                        print(f"  SAVE FAIL {inst} {e}", flush=True)
                if done == 1 or done % 200 == 0 or done == len(jobs):
                    print(
                        f"  progress {done}/{len(jobs)} bars+={bars_in} "
                        f"saved={saved} fail={fail} {time.time() - t0:.0f}s",
                        flush=True,
                    )

    for inst in list(buckets):
        try:
            flush_inst(inst)
        except Exception as e:
            print(f"  SAVE FAIL {inst} {e}", flush=True)
            fail += 1

    print(
        f"prefetch done jobs={len(jobs)} bars+={bars_in} saved={saved} "
        f"fail={fail} {time.time() - t0:.1f}s",
        flush=True,
    )
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
