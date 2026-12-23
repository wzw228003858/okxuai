#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check local 1H USDT-SWAP coverage for historical BT windows."""
from __future__ import annotations

import bisect
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

BJ = timezone(timedelta(hours=8))
CANDLE = ROOT / "data" / "candles"
MIN_BARS = 24

WINS = [
    ("22→23", "2022-09-13", "2023-09-13"),
    ("23→24", "2023-09-13", "2024-09-13"),
    ("24→25", "2024-09-13", "2025-09-13"),
    ("25→26", "2025-09-13", "2026-09-13"),
]


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _inst_from_file(fp: Path) -> str:
    parts = fp.stem.split("_")  # BTC USDT SWAP 1H
    if len(parts) >= 4 and parts[-1] == "1H":
        return f"{parts[0]}-{parts[1]}-{parts[2]}"
    return fp.stem


def main() -> int:
    windows = [(n, _ms(a), _ms(b) + 23 * 3_600_000) for n, a, b in WINS]
    files = sorted(CANDLE.glob("*_USDT_SWAP_1H.json"))
    print(f"local 1H USDT-SWAP files = {len(files)}")

    uni_path = ROOT / "runs" / "universe_all_usdt_swap.json"
    live_n = None
    if uni_path.exists():
        raw = json.loads(uni_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            live_n = len(raw)
        elif isinstance(raw, dict):
            live_n = len(raw.get("instruments") or raw.get("instIds") or raw.get("insts") or [])
        print(
            f"universe_all_usdt_swap.json n={live_n} "
            f"mtime={datetime.fromtimestamp(uni_path.stat().st_mtime, BJ):%Y-%m-%d %H:%M}"
        )

    # optional: exchange live count (skip if offline)
    if os.environ.get("BT_CHECK_EXCHANGE", "").strip() in {"1", "true", "yes"}:
        try:
            from okxuai.history import ensure_missing_usdt_swap_1h

            sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=True)
            print("exchange sync:", sync)
        except Exception as e:
            print("exchange sync failed:", e)

    stats: dict[str, dict] = {
        n: {"cover": 0, "partial": 0, "none": 0, "bars": 0, "short_span": 0}
        for n, _, _ in WINS
    }
    # BT-like: after trim, keep inst if any bar in [lo,hi] (see h18._trim)
    cover_insts: dict[str, list[str]] = {n: [] for n, _, _ in WINS}

    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not data:
            for n, _, _ in WINS:
                stats[n]["none"] += 1
            continue
        stamps = [int(r[0]) for r in data]
        inst = _inst_from_file(fp)
        for n, t0, t1 in windows:
            i0 = bisect.bisect_left(stamps, t0)
            i1 = bisect.bisect_right(stamps, t1)
            nb = i1 - i0
            if nb >= MIN_BARS:
                stats[n]["cover"] += 1
                stats[n]["bars"] += nb
                cover_insts[n].append(inst)
            elif nb > 0:
                stats[n]["partial"] += 1
                cover_insts[n].append(inst)  # BT trim may still keep
            else:
                stats[n]["none"] += 1

    print()
    print(f"=== overlap with BT windows (>= {MIN_BARS} bars = 'full-ish') ===")
    print(f"{'window':<8} {'>=24bars':>8} {'1-23bars':>8} {'no_olap':>8} {'avg_bars':>10}")
    for n, _, _ in WINS:
        s = stats[n]
        avg = (s["bars"] / s["cover"]) if s["cover"] else 0
        print(
            f"{n:<8} {s['cover']:>8} {s['partial']:>8} {s['none']:>8} {avg:>10.0f}"
        )

    print()
    print("=== any-bar-in-window (closer to BT trim maps len) ===")
    for n, _, _ in WINS:
        any_n = stats[n]["cover"] + stats[n]["partial"]
        print(f"  {n}: {any_n} insts with >=1 bar in window")

    print()
    print("BT job logs previously reported trimmed insts:")
    print("  22→23: 88 | 23→24: 128 | 24→25: 188 | last1y≈460")
    print()
    print("Verdict:")
    # last1y file count vs cover
    last = "25→26"
    any_last = stats[last]["cover"] + stats[last]["partial"]
    if live_n and any_last < live_n * 0.9:
        print(
            f"  - Current window: local cover {any_last} vs universe file {live_n} "
            f"→ MISSING ~{live_n - any_last} vs listed universe"
        )
    else:
        print(f"  - Current last1y-ish: local any-bar={any_last} (files={len(files)})")
    for n, _, _ in WINS[:-1]:
        any_n = stats[n]["cover"] + stats[n]["partial"]
        print(
            f"  - {n}: only {any_n} local coins have K in that year "
            f"(not today's ~{len(files)} — many listings didn't exist yet, "
            f"OR local history never backfilled)"
        )

    # How many of TODAY's files have history going back to 2022-09?
    t_old = _ms("2022-09-13")
    back_to_2022 = 0
    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data and int(data[0][0]) <= t_old:
            back_to_2022 += 1
    print()
    print(
        f"files whose FIRST bar <= 2022-09-13: {back_to_2022}/{len(files)} "
        f"(true long history on disk)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
