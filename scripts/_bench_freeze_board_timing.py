#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Simulate BJ hour-open (:00) 1H open24 freeze build; time each phase.

Scenarios (all target *current* BJ hour floor = the bar that appears at :00):
  hour00_live     — live path at :00: disk read + HTTP tip for missing hour open
  hour00_prewarm  — same HTTP, but report tip_limit=5 vs 36 (24 closed bars on disk)
  hour00_ideal    — disk already has hour open (0 HTTP); upper bound if prewarm tipped

Run: python scripts/_bench_freeze_board_timing.py
Env: OKXUAI_RANK_WORKERS (default 4)
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import requests  # noqa: E402

from okxuai.history import (  # noqa: E402
    bj_hour_floor_ms,
    fetch_tip_candles,
    load_stored_candles,
    merge_by_ts,
    recent_1h_closed_coverage,
)
from okxuai.runtime_limits import rank_max_workers  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY_MS = 86_400_000
HOUR_MS = 3_600_000
PUBLIC = (os.getenv("OKX_BASE_URL") or "https://www.okx.com").rstrip("/")
OUT = ROOT / "runs" / "bt_flows" / "bench_freeze_board_timing_hour00.json"
MIN_VOL = 20e6
LIQUID_N = 250


def _quote_vol_row(row: list[str]) -> float:
    try:
        if len(row) > 7 and row[7] not in ("", None):
            return float(row[7])
        if len(row) > 6:
            return float(row[6]) * float(row[4])
    except Exception:
        return 0.0
    return 0.0


def fetch_universe() -> list[str]:
    r = requests.get(
        f"{PUBLIC}/api/v5/market/tickers",
        params={"instType": "SWAP"},
        timeout=12,
    )
    r.raise_for_status()
    out: list[str] = []
    for t in r.json().get("data") or []:
        inst = str(t.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        base = inst.split("-")[0]
        if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")):
            continue
        out.append(inst)
    return out


def _tip_limit_for(stored: list, hour_ts: int) -> int:
    tip_limit = 36
    try:
        present, need, _ = recent_1h_closed_coverage(
            stored, need_bars=24, hour_floor_ms=int(hour_ts)
        )
        if present >= need:
            tip_limit = 5
    except Exception:
        pass
    raw = (os.getenv("BOARD_1H_TIP_LIMIT") or "").strip()
    if raw:
        try:
            tip_limit = max(3, min(100, int(float(raw))))
        except Exception:
            pass
    return tip_limit


def load_one(
    inst: str,
    hour_ts: int,
    *,
    allow_tip: bool,
    force_disk_hour: bool = False,
) -> dict:
    """Load 1H rows for one inst. force_disk_hour skips HTTP (ideal prewarm at :00)."""
    t0 = time.perf_counter()
    stored: list[list[str]] = []
    try:
        stored = load_stored_candles(inst, "1H") or []
    except Exception:
        stored = []
    t_disk = time.perf_counter() - t0

    have_need = False
    if stored:
        try:
            want = int(hour_ts)
            for row in stored:
                if int(float(row[0])) == want:
                    have_need = True
                    break
        except Exception:
            have_need = False

    prewarm_24 = False
    try:
        present, need, _ = recent_1h_closed_coverage(
            stored, need_bars=24, hour_floor_ms=int(hour_ts)
        )
        prewarm_24 = present >= need
    except Exception:
        prewarm_24 = False

    tip_limit = 0
    t_http = 0.0
    rows = stored
    tip_n = 0
    if force_disk_hour:
        have_need = True  # ideal: treat as already tipped
    elif allow_tip and not have_need:
        tip_limit = _tip_limit_for(stored, hour_ts)
        t1 = time.perf_counter()
        tip: list[list[str]] = []
        try:
            tip = fetch_tip_candles(inst, "1H", limit=tip_limit) or []
        except Exception:
            tip = []
        t_http = time.perf_counter() - t1
        tip_n = len(tip)
        if tip and stored:
            rows = merge_by_ts(stored, tip)
        elif tip:
            rows = tip
        # Re-check after tip
        if rows:
            try:
                have_need = any(int(float(r[0])) == int(hour_ts) for r in rows)
            except Exception:
                pass

    return {
        "inst": inst,
        "disk_sec": t_disk,
        "http_sec": t_http,
        "have_need_before": have_need if force_disk_hour else (have_need and t_http == 0),
        "have_need_after": have_need,
        "prewarm_24_closed": prewarm_24,
        "tip_limit": tip_limit,
        "tip_bars": tip_n,
        "rows": rows,
    }


def compute_rank(rows_by: dict[str, list], hour_ts: int) -> dict:
    prev = hour_ts - DAY_MS
    vol_from = hour_ts - DAY_MS
    t0 = time.perf_counter()
    rets: dict[str, float] = {}
    vols: dict[str, float] = {}
    n_miss_open = n_miss_prev = 0
    for inst, rows in rows_by.items():
        by_ts: dict[int, list[str]] = {}
        for r in rows:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        r_now = by_ts.get(hour_ts)
        r_prev = by_ts.get(prev)
        if not r_now:
            n_miss_open += 1
            continue
        if not r_prev:
            n_miss_prev += 1
            continue
        try:
            o_now = float(r_now[1])
            o_prev = float(r_prev[1])
        except Exception:
            continue
        if o_now <= 0 or o_prev <= 0:
            continue
        vol = 0.0
        t = vol_from
        while t < hour_ts:
            row = by_ts.get(t)
            if row:
                vol += _quote_vol_row(row)
            t += HOUR_MS
        if vol < MIN_VOL:
            continue
        rets[inst] = o_now / o_prev - 1.0
        vols[inst] = vol
    t_compute = time.perf_counter() - t0

    t1 = time.perf_counter()
    if LIQUID_N > 0 and len(vols) > LIQUID_N:
        keep = set(sorted(vols, key=vols.get, reverse=True)[:LIQUID_N])
        rets = {k: rets[k] for k in keep}
        vols = {k: vols[k] for k in keep}
    t_top = time.perf_counter() - t1

    return {
        "n_ok": len(rets),
        "n_miss_open": n_miss_open,
        "n_miss_prev": n_miss_prev,
        "compute_sec": t_compute,
        "top250_sec": t_top,
    }


def run_scenario(
    insts: list[str],
    hour_ts: int,
    *,
    allow_tip: bool,
    force_disk_hour: bool,
    label: str,
) -> dict:
    workers = rank_max_workers()
    t_all = time.perf_counter()

    disk_total = http_total = 0.0
    n_prewarm_24 = n_tip5 = n_tip36 = n_have_before = n_have_after = 0
    n_http = n_fail = 0
    rows_by: dict[str, list] = {}

    t_scan0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [
            ex.submit(
                load_one,
                i,
                hour_ts,
                allow_tip=allow_tip,
                force_disk_hour=force_disk_hour,
            )
            for i in insts
        ]
        for fut in as_completed(futs):
            try:
                r = fut.result()
            except Exception:
                n_fail += 1
                continue
            disk_total += float(r["disk_sec"])
            http_total += float(r["http_sec"])
            if r.get("prewarm_24_closed"):
                n_prewarm_24 += 1
            if r["tip_limit"] == 5:
                n_tip5 += 1
            elif r["tip_limit"] >= 36:
                n_tip36 += 1
            if r["http_sec"] > 0:
                n_http += 1
            if r.get("have_need_after"):
                n_have_after += 1
            if r["rows"]:
                rows_by[r["inst"]] = r["rows"]
    t_scan = time.perf_counter() - t_scan0

    rank = compute_rank(rows_by, hour_ts)
    t_all_sec = time.perf_counter() - t_all

    return {
        "label": label,
        "allow_tip": allow_tip,
        "force_disk_hour": force_disk_hour,
        "workers": workers,
        "n_universe": len(insts),
        "n_rows": len(rows_by),
        "n_prewarm_24_closed_on_disk": n_prewarm_24,
        "n_tip_would_be_5_bars": n_tip5,
        "n_tip_would_be_36_bars": n_tip36,
        "n_http_called": n_http,
        "n_have_hour_open_after": n_have_after,
        "n_load_fail": n_fail,
        "n_ok": rank["n_ok"],
        "n_miss_open": rank["n_miss_open"],
        "n_miss_prev": rank["n_miss_prev"],
        "rows_by": rows_by,
        "sec": {
            "total": round(t_all_sec, 3),
            "scan_wall": round(t_scan, 3),
            "scan_disk_sum": round(disk_total, 3),
            "scan_http_sum": round(http_total, 3),
            "compute_open24_vol": round(rank["compute_sec"], 3),
            "top250_filter": round(rank["top250_sec"], 3),
        },
    }


def disk_state_probe(insts: list[str], hour_ts: int) -> dict:
    """Quick probe: at simulated :00, how many already have hour open / 24 bars."""
    n_open = n_24 = 0
    t0 = time.perf_counter()
    for inst in insts:
        try:
            stored = load_stored_candles(inst, "1H") or []
        except Exception:
            continue
        try:
            if any(int(float(r[0])) == int(hour_ts) for r in stored):
                n_open += 1
        except Exception:
            pass
        try:
            present, need, _ = recent_1h_closed_coverage(
                stored, need_bars=24, hour_floor_ms=int(hour_ts)
            )
            if present >= need:
                n_24 += 1
        except Exception:
            pass
    return {
        "sec": round(time.perf_counter() - t0, 3),
        "n_have_hour_open_on_disk": n_open,
        "n_have_24_closed_bars": n_24,
        "n_need_http_tip_at_hour00": len(insts) - n_open,
    }


def main() -> None:
    import platform

    now = datetime.now(BJ)
    hour_ts = bj_hour_floor_ms()
    hour_key = datetime.fromtimestamp(hour_ts / 1000, BJ).strftime("%Y-%m-%dT%H")
    sec_past_hour = (now.timestamp() * 1000 - hour_ts) / 1000.0

    host = {
        "cpu_count": os.cpu_count(),
        "rank_workers": rank_max_workers(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "now_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "sec_past_hour_open": round(sec_past_hour, 1),
        "note": "Target hour_ts = BJ整点 open; scenario hour00_live = :00 missing open → HTTP tip all",
    }

    print(f"=== 整点冻榜模拟 hour={hour_key} now={host['now_bj']} +{sec_past_hour:.0f}s ===", flush=True)
    print(f"host={host}", flush=True)

    t0 = time.perf_counter()
    insts = fetch_universe()
    t_universe = time.perf_counter() - t0
    print(f"universe n={len(insts)} fetch={t_universe:.2f}s", flush=True)

    probe = disk_state_probe(insts, hour_ts)
    print(f"disk probe (整点时刻磁盘态): {json.dumps(probe, ensure_ascii=False)}", flush=True)

    print("\n--- S1 hour00_live (:00 实盘: 缺本小时 open → HTTP tip) ---", flush=True)
    s1_raw = run_scenario(
        insts, hour_ts, allow_tip=True, force_disk_hour=False, label="hour00_live"
    )
    rows_s1 = dict(s1_raw.pop("rows_by", {}))
    s1 = s1_raw
    print(json.dumps(s1, ensure_ascii=False, indent=2), flush=True)

    print("\n--- S2 hour00_disk_read (:00 读盘-only, 无 HTTP — 整点 open 尚未落盘) ---", flush=True)
    s2 = run_scenario(
        insts, hour_ts, allow_tip=False, force_disk_hour=False, label="hour00_disk_read"
    )
    s2.pop("rows_by", None)
    print(json.dumps(s2, ensure_ascii=False, indent=2), flush=True)

    print("\n--- S3 hour00_ideal (理想: open 已在盘, 0 HTTP — 仅读盘+计算) ---", flush=True)
    t3 = time.perf_counter()
    t_read0 = time.perf_counter()
    rows_ideal: dict[str, list] = {}
    for inst in insts:
        try:
            rows = load_stored_candles(inst, "1H") or []
        except Exception:
            rows = []
        if rows:
            rows_ideal[inst] = rows
    t_read = time.perf_counter() - t_read0
    rank3 = compute_rank(rows_ideal, hour_ts)
    s3 = {
        "label": "hour00_ideal_disk",
        "note": "parallel tip results NOT saved; n_ok=0 unless hour open on disk",
        "n_universe": len(insts),
        "n_rows": len(rows_ideal),
        "n_ok": rank3["n_ok"],
        "n_miss_open": rank3["n_miss_open"],
        "sec": {
            "total": round(time.perf_counter() - t3, 3),
            "disk_read_sequential": round(t_read, 3),
            "compute_open24_vol": round(rank3["compute_sec"], 3),
        },
    }
    print(json.dumps(s3, ensure_ascii=False, indent=2), flush=True)

    print("\n--- S4 hour00_post_tip (tip 已完成: 仅 open24 计算, 0 HTTP/读盘) ---", flush=True)
    t4 = time.perf_counter()
    rank4 = compute_rank(rows_s1, hour_ts)
    s4 = {
        "label": "hour00_compute_only",
        "note": "uses S1 in-memory rows after tip — lower bound once data ready",
        "n_rows": len(rows_s1),
        "n_ok": rank4["n_ok"],
        "sec": {
            "total": round(time.perf_counter() - t4, 3),
            "compute_open24_vol": round(rank4["compute_sec"], 3),
        },
    }
    print(json.dumps(s4, ensure_ascii=False, indent=2), flush=True)

    out = {
        "simulation": "BJ_hour_open_freeze",
        "hour_key": hour_key,
        "hour_ts": hour_ts,
        "host": host,
        "universe_fetch_sec": round(t_universe, 3),
        "disk_probe_at_start": probe,
        "scenarios": {
            "hour00_live": s1,
            "hour00_disk_read": s2,
            "hour00_ideal_disk": s3,
            "hour00_compute_only": s4,
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
