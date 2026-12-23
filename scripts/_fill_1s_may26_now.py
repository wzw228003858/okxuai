#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bulk-fill 1s hour shards: BJ 2026-05-01 → now.

Universe = live USDT-SWAP ∩ local 1H cache. Skip hours with no 1H bar,
skip shards already ≥1800 bars and not fake-flat. Persist every HTTP hour.
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
SINCE = datetime(2026, 5, 1, tzinfo=BJ)
UNI_JSON = ROOT / "runs" / "universe_all_usdt_swap.json"
LOG_DIR = ROOT / "runs" / "bt_flows"
COVER = 1_800


def _hours(now_ms: int | None = None) -> tuple[int, int]:
    t0 = int(SINCE.timestamp() * 1000)
    t0 = (t0 // HOUR) * HOUR
    now_ms = int(now_ms or time.time() * 1000)
    t1 = (now_ms // HOUR) * HOUR  # exclude forming hour
    return t0, t1


def _local_1h_insts() -> set[str]:
    out: set[str] = set()
    cdir = ROOT / "data" / "candles"
    if not cdir.is_dir():
        return out
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2])
        out.add(f"{base}-USDT-SWAP")
    return out


def _universe() -> list[tuple[str, int]]:
    import okxuai.history as hist

    items = hist.fetch_usdt_swap_instruments(write_cache=True)
    live = {}
    for it in items:
        inst = str(it.get("instId") or "").strip()
        if not inst.endswith("-USDT-SWAP"):
            continue
        if hist.is_leveraged_swap_base(inst.split("-")[0]):
            continue
        try:
            lt = int(it.get("listTime") or 0)
        except Exception:
            lt = 0
        live[inst] = lt
    have_1h = _local_1h_insts()
    insts = sorted(set(live) & have_1h)
    print(
        f"universe live={len(live)} local_1h={len(have_1h)} intersect={len(insts)}",
        flush=True,
    )
    return [(i, live.get(i, 0)) for i in insts]


def _ok_shard(inst: str, h0: int) -> bool:
    from bt_intrabar import _1s_is_fake_flat, load_1s_hour_shard

    rows = load_1s_hour_shard(inst, h0)
    if not rows or len(rows) < COVER:
        return False
    if _1s_is_fake_flat(rows):
        return False
    return True


def fill_inst(inst: str, t0: int, t1: int, list_ms: int) -> dict:
    from bt_intrabar import _1s_is_fake_flat, save_1s_hour_shard
    from okxuai.history import fetch_history_candles, load_stored_candles

    pause = float(os.environ.get("FILL_PAUSE") or 0.04)
    have_1h: set[int] = set()
    for r in load_stored_candles(inst, "1H") or []:
        try:
            have_1h.add(int(float(r[0])))
        except Exception:
            continue
    n_skip = n_no1h = n_pull = n_thin = n_fake = n_fail = 0
    t_job = time.time()
    for h0 in range(t0, t1, HOUR):
        if list_ms and h0 + HOUR <= int(list_ms):
            n_no1h += 1
            continue
        if h0 not in have_1h:
            n_no1h += 1
            continue
        if _ok_shard(inst, h0):
            n_skip += 1
            continue
        try:
            rows = fetch_history_candles(
                inst,
                "1s",
                after_ms=h0,
                before_ms=h0 + HOUR,
                limit=300,
                pause=pause,
                max_pages=16,
                max_retries=4,
                timeout=20.0,
            )
            win = [r for r in (rows or []) if h0 <= int(float(r[0])) < h0 + HOUR]
        except Exception:
            n_fail += 1
            time.sleep(0.4)
            continue
        if win and _1s_is_fake_flat(win):
            n_fake += 1
            continue
        if save_1s_hour_shard(inst, h0, win):
            if len(win) >= COVER:
                n_pull += 1
            else:
                n_thin += 1
        else:
            n_thin += 1
    return {
        "inst": inst,
        "skip": n_skip,
        "no1h": n_no1h,
        "pull": n_pull,
        "thin": n_thin,
        "fake": n_fake,
        "fail": n_fail,
        "sec": round(time.time() - t_job, 1),
    }


def main() -> int:
    workers = int(os.environ.get("FILL_WORKERS") or 20)
    t0, t1 = _hours()
    n_h = max(0, (t1 - t0) // HOUR)
    insts = _universe()
    jobs = len(insts)
    print(
        f"jobs={jobs} workers={workers} hours={n_h} "
        f"{datetime.fromtimestamp(t0/1000, BJ):%Y-%m-%d %H}→"
        f"{datetime.fromtimestamp(t1/1000, BJ):%Y-%m-%d %H} BJ 1s",
        flush=True,
    )
    if jobs <= 0:
        return 2
    tot = {
        "skip": 0,
        "no1h": 0,
        "pull": 0,
        "thin": 0,
        "fake": 0,
        "fail": 0,
    }
    t_all = time.time()
    done = 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {
            ex.submit(fill_inst, inst, t0, t1, lt): inst for inst, lt in insts
        }
        for fut in as_completed(futs):
            inst = futs[fut]
            done += 1
            try:
                r = fut.result()
            except Exception as e:
                print(f"[{done}/{jobs}] FAIL {inst} {e}", flush=True)
                tot["fail"] += 1
                continue
            for k in tot:
                tot[k] += int(r.get(k) or 0)
            print(
                f"[{done}/{jobs}] {r['inst']} pull={r['pull']} skip={r['skip']} "
                f"thin={r['thin']} fake={r['fake']} fail={r['fail']} "
                f"no1h={r['no1h']} {r['sec']}s | "
                f"tot pull={tot['pull']} skip={tot['skip']} fail={tot['fail']}",
                flush=True,
            )
    print(
        f"DONE 1s may26→now jobs={jobs} workers={workers} "
        f"pull={tot['pull']} skip={tot['skip']} thin={tot['thin']} "
        f"fake={tot['fake']} fail={tot['fail']} no1h={tot['no1h']} "
        f"({time.time()-t_all:.0f}s)",
        flush=True,
    )
    out = LOG_DIR / "F_fill_1s_may26_now_summary.json"
    out.write_text(
        json.dumps(
            {"jobs": jobs, "workers": workers, "hours": n_h, "t0": t0, "t1": t1, **tot},
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0 if tot["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
