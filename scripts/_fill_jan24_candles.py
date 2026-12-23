#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fill local candles for BJ 2024-01 (1H→1m) for USDT-SWAP listed by then.

Skips instruments with listTime >= 2024-02-01. Merges into data/candles/.
Does NOT bulk 30s/1s (IntraBar pulls those on demand).

  python scripts/_fill_jan24_candles.py
  FILL_WORKERS=8 FILL_PAUSE=0.05 python scripts/_fill_jan24_candles.py --bars 1H,30m,15m,5m,1m
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)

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

from fill_candles_2021_now import fetch_universe  # noqa: E402
from okxuai.history import (  # noqa: E402
    bar_ms,
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
T0 = int(datetime(2024, 1, 1, tzinfo=BJ).timestamp() * 1000)
T1 = int(datetime(2024, 2, 1, tzinfo=BJ).timestamp() * 1000)
BARS = tuple(
    x.strip()
    for x in (os.environ.get("FILL_BARS") or "1H,30m,15m,5m,1m").split(",")
    if x.strip()
)
WORKERS = int(os.environ.get("FILL_WORKERS") or 8)
PAUSE = float(os.environ.get("FILL_PAUSE") or 0.05)
COVER = float(os.environ.get("FILL_COVER") or 0.98)
LOG = Path(
    os.environ.get("FILL_LOG")
    or str(ROOT / "runs" / "bt_flows" / "F_fill_jan24_candles.log")
)


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _list_ms(item: dict) -> int:
    for k in ("listTime", "list_time", "listTs"):
        try:
            v = int(float(item.get(k) or 0))
            if v > 0:
                return v
        except Exception:
            pass
    return 0


def _win_ok(inst: str, bar: str, start: int, end: int) -> tuple[bool, int, int]:
    ms = bar_ms(bar)
    expect = max(1, (end - start) // ms)
    rows = load_stored_candles(inst, bar) or []
    win = [r for r in rows if start <= int(float(r[0])) < end]
    return len(win) >= expect * COVER, len(win), expect


def fill_window(inst: str, bar: str, start: int, end: int) -> str:
    ok, have, expect = _win_ok(inst, bar, start, end)
    if ok:
        return f"SKIP {inst} {bar} n={have}/{expect}"
    t0 = time.time()
    _log(f"FETCH {inst} {bar} have={have}/{expect}")
    stop = threading.Event()

    def _beat() -> None:
        while not stop.wait(30.0):
            _log(f"FETCH still {inst} {bar} {time.time() - t0:.0f}s")

    hb = threading.Thread(target=_beat, name=f"hb-{inst}-{bar}", daemon=True)
    hb.start()
    try:
        fetched = fetch_history_candles(
            inst,
            bar,
            after_ms=start - bar_ms(bar),
            before_ms=end,
            pause=PAUSE,
        )
        disk = load_stored_candles(inst, bar) or []
        merged = merge_by_ts(disk, fetched)
        save_stored_candles(inst, bar, merged)
        ok2, have2, expect2 = _win_ok(inst, bar, start, end)
        tag = "OK" if ok2 else "THIN"
        return (
            f"{tag} {inst} {bar} win={have2}/{expect2} "
            f"fetched={len(fetched)} ({time.time()-t0:.1f}s)"
        )
    except Exception as e:
        return f"FAIL {inst} {bar} {e!s:.140} ({time.time()-t0:.1f}s)"
    finally:
        stop.set()


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", default=",".join(BARS))
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--no-refresh-universe", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument(
        "--start",
        default="",
        help="BJ day YYYY-MM-DD (inclusive). Default 2024-01-01.",
    )
    ap.add_argument(
        "--end",
        default="",
        help="BJ day YYYY-MM-DD (exclusive). Default 2024-02-01.",
    )
    args = ap.parse_args()
    bars = tuple(x.strip() for x in str(args.bars).split(",") if x.strip())
    for b in bars:
        if b in {"30s", "1s"}:
            _log(f"REFUSE bulk {b} — IntraBar pulls on demand only")
            return 2

    t0 = T0
    t1 = T1
    if str(args.start or "").strip():
        t0 = int(
            datetime.strptime(str(args.start).strip(), "%Y-%m-%d")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
    if str(args.end or "").strip():
        t1 = int(
            datetime.strptime(str(args.end).strip(), "%Y-%m-%d")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
    if t1 <= t0:
        _log(f"bad window start={t0} end={t1}")
        return 2

    items = fetch_universe(refresh=not args.no_refresh_universe)
    jobs: list[tuple[str, str, int, int]] = []
    skipped_new = 0
    for it in items:
        inst = str(it.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        lm = _list_ms(it)
        if lm >= t1:
            skipped_new += 1
            continue
        start = max(t0, lm) if lm > 0 else t0
        if start >= t1:
            skipped_new += 1
            continue
        for bar in bars:
            jobs.append((inst, bar, start, t1))
    if args.limit > 0:
        # limit instruments, keep all bars for those
        insts = []
        seen = set()
        for inst, bar, s, e in jobs:
            if inst not in seen:
                seen.add(inst)
                insts.append(inst)
            if len(insts) >= args.limit:
                break
        keep = set(insts)
        jobs = [j for j in jobs if j[0] in keep]

    # workers<=0 or FILL_WORKERS=jobs → one thread per job
    _w_env = str(os.environ.get("FILL_WORKERS") or "").strip().lower()
    if int(args.workers) <= 0 or _w_env in {"jobs", "all", "n"}:
        n_workers = max(1, len(jobs))
    else:
        n_workers = max(1, int(args.workers))

    tag = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m")
    _log(
        f"START {tag} fill bars={bars} jobs={len(jobs)} workers={n_workers} "
        f"skip_listed_after={skipped_new} [{args.start or '2024-01-01'}..{args.end or '2024-02-01'})"
    )
    n_ok = n_skip = n_thin = n_fail = 0
    failed: list[tuple[str, str, int, int]] = []
    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        futs = {
            ex.submit(fill_window, inst, bar, s, e): (inst, bar, s, e)
            for inst, bar, s, e in jobs
        }
        done = 0
        for fut in as_completed(futs):
            done += 1
            job = futs[fut]
            msg = fut.result()
            if msg.startswith("SKIP"):
                n_skip += 1
            elif msg.startswith("OK"):
                n_ok += 1
            elif msg.startswith("THIN"):
                n_thin += 1
            else:
                n_fail += 1
                failed.append(job)
            # Every job: so long HTTP pages don't look "stuck"
            _log(
                f"[{done}/{len(futs)}] {msg} | "
                f"ok={n_ok} skip={n_skip} thin={n_thin} fail={n_fail}"
            )
            if done % 10 == 0 or done == len(futs):
                _log(
                    f"progress {done}/{len(futs)} ok={n_ok} skip={n_skip} "
                    f"thin={n_thin} fail={n_fail}"
                )
    # Network flakes (Max retries) ≠「没 1m」：降并发再扫一轮 FAIL。
    if failed:
        rw = max(1, min(3, int(args.workers) // 3 or 1))
        _log(f"RETRY fail={len(failed)} workers={rw} (rate-limit soft)")
        time.sleep(2.0)
        still: list[tuple[str, str, int, int]] = []
        n_retry_ok = 0
        with ThreadPoolExecutor(max_workers=rw) as ex:
            futs2 = {
                ex.submit(fill_window, inst, bar, s, e): (inst, bar, s, e)
                for inst, bar, s, e in failed
            }
            for fut in as_completed(futs2):
                job = futs2[fut]
                msg = fut.result()
                if msg.startswith(("OK", "SKIP", "THIN")):
                    n_retry_ok += 1
                    n_fail -= 1
                    if msg.startswith("OK"):
                        n_ok += 1
                    elif msg.startswith("SKIP"):
                        n_skip += 1
                    else:
                        n_thin += 1
                    _log(f"RETRY {msg}")
                else:
                    still.append(job)
                    _log(f"RETRY_FAIL {msg}")
        failed = still
        _log(f"RETRY done recovered={n_retry_ok} still_fail={len(failed)}")
    _log(f"DONE ok={n_ok} skip={n_skip} thin={n_thin} fail={n_fail} log={LOG}")
    if failed:
        _log(
            "still_fail (BT will HTTP-on-demand; dual-touch miss → raise, "
            "not 1H guess): "
            + ",".join(f"{a}/{b}" for a, b, _, _ in failed[:40])
        )
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
