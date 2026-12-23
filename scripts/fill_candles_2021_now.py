#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fill local candle stores: 2021-01-01 → now, skip if already covered.

Universe: all live USDT-SWAP (excl. leveraged tokens).
Bars (drill-down order + base 1H):
  1H → 30m → 15m → 5m → 1m
  30s/1s NOT bulk-filled (bt-intrabar: only ambiguous 1-minute windows).

Skip rule: store oldest ≤ max(2021-01-01, listTime) and tip within TIP_OK_H hours.
Existing bars are kept; only backfill older / forward-fill tip gaps.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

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

import okxuai.history as hist  # noqa: E402
from okxuai.history import (  # noqa: E402
    bar_ms,
    extend_stored_candles,
    fetch_candles_after,
    fetch_tip_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
UNI_JSON = ROOT / "runs" / "universe_all_usdt_swap.json"
LOG_DIR = ROOT / "runs" / "bt_flows"

# Base + drill-down cascade (see scripts/bt_intrabar.py CASCADE).
# 1m omitted by default (full-universe 2021→now 1m is huge; pass --bars …,1m or FILL_INCLUDE_1M=1).
# 30s/1s never bulk-filled (only ambiguous 1-minute windows in bt_intrabar).
DEFAULT_BARS = ("1H", "30m", "15m", "5m")
if os.environ.get("FILL_INCLUDE_1M", "").strip() in {"1", "true", "yes"}:
    DEFAULT_BARS = (*DEFAULT_BARS, "1m")
TIP_OK_H = float(os.environ.get("FILL_TIP_OK_H") or 6.0)
PAUSE = float(os.environ.get("FILL_PAUSE") or 0.06)
WORKERS = int(os.environ.get("FILL_WORKERS") or max(4, min(12, (os.cpu_count() or 8) - 2)))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fill_candles")


def floor_ms() -> int:
    return int(FLOOR.timestamp() * 1000)


def fetch_universe(*, refresh: bool = True) -> list[dict]:
    """Default: always refresh from OKX so newly listed swaps enter the fill set."""
    if not refresh and UNI_JSON.exists():
        try:
            cached = json.loads(UNI_JSON.read_text(encoding="utf-8"))
            items = list(cached.get("instruments") or [])
            if len(items) >= 100:
                print(f"universe cached n={len(items)} {UNI_JSON}", flush=True)
                return items
        except Exception:
            pass
    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            out = hist.fetch_usdt_swap_instruments(write_cache=True)
            print(f"universe refreshed n={len(out)} → {UNI_JSON}", flush=True)
            return out
        except Exception as e:
            last_err = e
            time.sleep(min(3 * attempt, 20))
    raise RuntimeError(f"instruments fetch failed: {last_err}")


def target_after_ms(list_ms: int) -> int:
    """Earliest ts we care about: max(2021-01-01, listTime − 1d buffer)."""
    flo = floor_ms()
    if list_ms and list_ms > 0:
        return max(flo, int(list_ms) - 86_400_000)
    return flo


def coverage_ok(inst: str, bar: str, list_ms: int) -> tuple[bool, str]:
    rows = load_stored_candles(inst, bar)
    if not rows:
        return False, "empty"
    ms = bar_ms(bar)
    oldest = int(rows[0][0])
    newest = int(rows[-1][0])
    need_after = target_after_ms(list_ms)
    tip_lag_h = (time.time() * 1000 - newest) / 3_600_000
    cover = oldest <= need_after + ms
    tip = tip_lag_h <= TIP_OK_H
    lo = datetime.fromtimestamp(oldest / 1000, BJ).strftime("%Y-%m-%d")
    hi = datetime.fromtimestamp(newest / 1000, BJ).strftime("%Y-%m-%d")
    if cover and tip:
        return True, f"SKIP n={len(rows)} {lo}→{hi} tip_lag={tip_lag_h:.1f}h"
    why = []
    if not cover:
        why.append(f"need_older(have={lo} want≤{datetime.fromtimestamp(need_after/1000,BJ):%Y-%m-%d})")
    if not tip:
        why.append(f"need_tip(lag={tip_lag_h:.1f}h)")
    return False, f"n={len(rows)} {lo}→{hi} " + ",".join(why)


def fill_one(inst: str, bar: str, list_ms: int) -> tuple[str, str, str]:
    """Returns (inst, bar, message)."""
    t0 = time.time()
    ok, msg = coverage_ok(inst, bar, list_ms)
    if ok:
        return inst, bar, f"{msg} ({time.time()-t0:.1f}s)"

    need_after = target_after_ms(list_ms)
    days = max(7.0, (time.time() * 1000 - need_after) / 86_400_000 + 2.0)
    try:
        rows = extend_stored_candles(inst, bar, target_days=days, pause=PAUSE)
        # ensure tip / forward gap even if extend thought cover was enough
        if rows:
            newest = int(rows[-1][0])
            if time.time() * 1000 - newest > bar_ms(bar) * 1.5:
                try:
                    tip = fetch_tip_candles(inst, bar, limit=300, max_retries=3, timeout=20)
                    gap = fetch_candles_after(inst, bar, after_ts_ms=newest, pause=PAUSE)
                    rows = merge_by_ts(rows, tip, gap)
                    save_stored_candles(inst, bar, rows)
                except Exception as e:
                    log.warning("tip/gap %s %s: %s", inst, bar, e)
        n = len(rows or [])
        if n:
            lo = datetime.fromtimestamp(int(rows[0][0]) / 1000, BJ).strftime("%Y-%m-%d")
            hi = datetime.fromtimestamp(int(rows[-1][0]) / 1000, BJ).strftime("%Y-%m-%d")
            return inst, bar, f"OK n={n} {lo}→{hi} ({time.time()-t0:.1f}s)"
        return inst, bar, f"EMPTY ({time.time()-t0:.1f}s)"
    except Exception as e:
        partial = load_stored_candles(inst, bar)
        if partial:
            lo = datetime.fromtimestamp(int(partial[0][0]) / 1000, BJ).strftime("%Y-%m-%d")
            hi = datetime.fromtimestamp(int(partial[-1][0]) / 1000, BJ).strftime("%Y-%m-%d")
            return (
                inst,
                bar,
                f"PARTIAL n={len(partial)} {lo}→{hi} err={e!s:.120} ({time.time()-t0:.1f}s)",
            )
        return inst, bar, f"FAIL {e!s:.160} ({time.time()-t0:.1f}s)"


def main() -> int:
    ap = argparse.ArgumentParser(description="Fill candles 2021→now, skip covered")
    ap.add_argument(
        "--bars",
        default=",".join(DEFAULT_BARS),
        help="comma bars in order (default 1H,30m,15m,5m,1m)",
    )
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument(
        "--floor",
        default=os.environ.get("FILL_FLOOR") or "2021-01-01",
        help="backfill floor date YYYY-MM-DD (BJ); default 2021-01-01 or FILL_FLOOR",
    )
    ap.add_argument(
        "--refresh-universe",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="refresh OKX instrument list (default: on; use --no-refresh-universe for cache)",
    )
    ap.add_argument("--only-bar", default="", help="single bar override")
    ap.add_argument("--limit", type=int, default=0, help="debug: first N instruments")
    ap.add_argument(
        "--retry-log",
        default="",
        help="only retry FAIL lines from a previous fill_candles_*.log",
    )
    args = ap.parse_args()

    global FLOOR
    try:
        FLOOR = datetime.strptime(str(args.floor).strip()[:10], "%Y-%m-%d").replace(
            tzinfo=BJ
        )
    except Exception as e:
        print(f"bad --floor {args.floor!r}: {e}", flush=True)
        return 2

    retry_pairs: list[tuple[str, str]] | None = None
    if args.retry_log:
        import re

        p = Path(args.retry_log)
        if not p.exists():
            print(f"retry-log not found: {p}", flush=True)
            return 2
        seen: set[tuple[str, str]] = set()
        pairs: list[tuple[str, str]] = []
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\[(\S+) \d+/\d+\] (\S+): FAIL", line)
            if not m:
                continue
            bar, inst = m.group(1), m.group(2)
            key = (inst, bar)
            if key in seen:
                continue
            seen.add(key)
            pairs.append(key)
        if not pairs:
            print(f"no FAIL lines in {p}", flush=True)
            return 0
        retry_pairs = pairs
        bars = sorted({b for _, b in pairs}, key=lambda x: list(DEFAULT_BARS).index(x) if x in DEFAULT_BARS else 99)
        print(f"retry {len(pairs)} fail jobs from {p}", flush=True)
    else:
        bars = [b.strip() for b in (args.only_bar or args.bars).split(",") if b.strip()]
    for b in bars:
        if b in ("30s", "1s"):
            print(
                f"REFUSE bulk {b}: drill-down only pulls 30s/1s for ambiguous 1m windows",
                flush=True,
            )
            return 2
        if b not in hist.BAR_MS:
            print(f"unknown bar {b}", flush=True)
            return 2

    items = fetch_universe(refresh=bool(args.refresh_universe))
    by_inst = {it["instId"]: int(it.get("listTime") or 0) for it in items}
    if args.limit > 0 and retry_pairs is None:
        items = items[: args.limit]

    workers = max(1, min(int(args.workers), 24))
    print(
        f"fill floor={FLOOR.date()} → now | bars={bars} | "
        f"inst={len(retry_pairs) if retry_pairs is not None else len(items)} "
        f"workers={workers} tip_ok≤{TIP_OK_H}h pause={PAUSE} "
        f"(skip covered; no 30s/1s bulk)",
        flush=True,
    )

    summary: dict[str, dict[str, int]] = {b: {"skip": 0, "ok": 0, "partial": 0, "fail": 0, "empty": 0} for b in bars}
    log_path = LOG_DIR / f"fill_candles_2021_{datetime.now(BJ):%Y%m%d_%H%M%S}.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_fp = log_path.open("w", encoding="utf-8")

    # Process bar-by-bar so 1H finishes before finer drill-down starts
    for bar in bars:
        if retry_pairs is not None:
            jobs = [
                (inst, bar, by_inst.get(inst, 0))
                for inst, b in retry_pairs
                if b == bar
            ]
        else:
            jobs = [(it["instId"], bar, int(it.get("listTime") or 0)) for it in items]
        if not jobs:
            continue
        print(f"\n=== bar={bar} jobs={len(jobs)} workers={workers} ===", flush=True)
        done = 0
        t_bar = time.time()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fill_one, i, b, lm): (i, b) for i, b, lm in jobs}
            for fut in as_completed(futs):
                inst, b, msg = fut.result()
                done += 1
                line = f"[{bar} {done}/{len(jobs)}] {inst}: {msg}"
                print(line, flush=True)
                log_fp.write(line + "\n")
                log_fp.flush()
                key = "skip"
                if msg.startswith("OK "):
                    key = "ok"
                elif msg.startswith("PARTIAL"):
                    key = "partial"
                elif msg.startswith("FAIL"):
                    key = "fail"
                elif msg.startswith("EMPTY"):
                    key = "empty"
                elif msg.startswith("SKIP"):
                    key = "skip"
                summary[bar][key] = summary[bar].get(key, 0) + 1
        print(
            f"=== {bar} done in {time.time()-t_bar:.0f}s "
            f"skip={summary[bar]['skip']} ok={summary[bar]['ok']} "
            f"partial={summary[bar]['partial']} fail={summary[bar]['fail']} "
            f"empty={summary[bar]['empty']} ===",
            flush=True,
        )

    log_fp.close()
    report = {
        "floor": str(FLOOR.date()),
        "bars": bars,
        "n_inst": len(items),
        "workers": workers,
        "tip_ok_h": TIP_OK_H,
        "summary": summary,
        "log": str(log_path),
        "note": "30s/1s not bulk-filled (intrabar only on ambiguous minute)",
    }
    out_json = LOG_DIR / "fill_candles_2021_summary.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {out_json}", flush=True)
    print(f"log {log_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
