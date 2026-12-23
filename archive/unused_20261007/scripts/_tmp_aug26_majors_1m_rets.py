#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aug26: BTC/ETH BJ-day returns — **1m only** (local first, HTTP fill every gap).

Hard rule: never use 1H/30m for these rets. Missing 1m bars → fetch from OKX,
merge, save, then compute.

ret = last_1m_close / first_1m_open - 1  (baseline day_open def on 1m spine)

  python scripts/_tmp_aug26_majors_1m_rets.py
"""
from __future__ import annotations

import csv
import os
import sys
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)

from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
BAR = "1m"
BAR_MS = 60_000
YEAR, MONTH = 2026, 8
INSTS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
MIN_BARS_DAY = 1000  # full day ≈1440; refuse thin days after HTTP
FLOW = ROOT / "runs" / "bt_flows"
OUT_CSV = FLOW / "F_aug26_btc_eth_1m_day_rets.csv"
OUT_TXT = FLOW / "F_aug26_btc_eth_1m_day_rets.txt"

THR_A = 0.01
THR_C = 0.003


def _ms(day: str, hm: str = "00:00") -> int:
    return int(
        datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M")
        .replace(tzinfo=BJ)
        .timestamp()
        * 1000
    )


def _ts(row) -> int:
    return int(float(row[0]))


def _o(row) -> float:
    return float(row[1])


def _c(row) -> float:
    return float(row[4])


def _gap_ranges(have: set[int], start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    gaps: list[tuple[int, int]] = []
    t = start_ms
    while t < end_ms:
        if t not in have:
            g0 = t
            while t < end_ms and t not in have:
                t += BAR_MS
            gaps.append((g0, t))
        else:
            t += BAR_MS
    return gaps


def _ensure_1m_window(inst: str, start_ms: int, end_ms: int) -> list:
    """1m only. Local first; any missing minute → HTTP history fill + save."""
    rows = load_stored_candles(inst, BAR) or []
    win = [r for r in rows if start_ms <= _ts(r) < end_ms]
    have = {_ts(r) for r in win}
    expect = (end_ms - start_ms) // BAR_MS
    gaps = _gap_ranges(have, start_ms, end_ms)
    miss = sum((b - a) // BAR_MS for a, b in gaps)
    print(
        f"{inst} 1m local win={len(win)}/{expect} miss={miss} gaps={len(gaps)}",
        flush=True,
    )
    if miss == 0:
        return sorted(win, key=_ts)

    print(f"  HTTP fill {inst} 1m miss={miss} (no 1H fallback)...", flush=True)
    fetched = fetch_history_candles(
        inst,
        BAR,
        after_ms=start_ms - BAR_MS,
        before_ms=end_ms,
        pause=0.08,
    )
    print(f"  fetched n={len(fetched)}", flush=True)
    merged = merge_by_ts(rows, fetched)
    if len(merged) != len(rows):
        save_stored_candles(inst, BAR, merged)
        print(f"  saved 1m store n={len(merged)} (was {len(rows)})", flush=True)
    win = [r for r in merged if start_ms <= _ts(r) < end_ms]
    have = {_ts(r) for r in win}
    gaps2 = _gap_ranges(have, start_ms, end_ms)
    miss2 = sum((b - a) // BAR_MS for a, b in gaps2)
    print(f"  after HTTP win={len(win)}/{expect} miss={miss2}", flush=True)
    if miss2 > expect * 0.02:
        raise SystemExit(
            f"ABORT {inst}: 1m still missing {miss2}/{expect} after HTTP — "
            "refuse non-1m fallback"
        )
    return sorted(win, key=_ts)


def _by_bj_day(rows: list) -> dict[str, list]:
    out: dict[str, list] = {}
    for r in rows:
        d = datetime.fromtimestamp(_ts(r) / 1000, BJ).strftime("%Y-%m-%d")
        out.setdefault(d, []).append(r)
    for d in out:
        out[d].sort(key=_ts)
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    last_d = monthrange(YEAR, MONTH)[1]
    start_ms = _ms(f"{YEAR}-{MONTH:02d}-01")
    end_ms = (
        _ms(f"{YEAR}-{MONTH + 1:02d}-01") if MONTH < 12 else _ms(f"{YEAR + 1}-01-01")
    )

    maps: dict[str, dict[str, list]] = {}
    for inst in INSTS:
        win = _ensure_1m_window(inst, start_ms, end_ms)
        maps[inst] = _by_bj_day(win)

    days = [f"{YEAR}-{MONTH:02d}-{d:02d}" for d in range(1, last_d + 1)]
    rows_out: list[dict] = []
    lines = [
        f"# Aug26 BTC/ETH day returns (1m ONLY; HTTP if missing)",
        f"window={YEAR}-{MONTH:02d}-01→{YEAR}-{MONTH:02d}-{last_d} BJ",
        "ret = last_1m_close / first_1m_open - 1",
        f"thr A both={THR_A:.1%}  C both={THR_C:.1%}",
        "",
        f"{'day':<12} {'btc%':>8} {'eth%':>8} {'avg%':>8} {'nb':>5} {'ne':>5} "
        f"{'A_L':>4} {'A_S':>4} {'C_L':>4} {'C_S':>4}",
    ]

    n_a_l = n_a_s = n_c_l = n_c_s = 0
    for day in days:
        btc_bars = maps["BTC-USDT-SWAP"].get(day) or []
        eth_bars = maps["ETH-USDT-SWAP"].get(day) or []
        btc_r = eth_r = None
        if len(btc_bars) >= MIN_BARS_DAY:
            o0, c1 = _o(btc_bars[0]), _c(btc_bars[-1])
            if o0 > 0 and c1 > 0:
                btc_r = c1 / o0 - 1.0
        if len(eth_bars) >= MIN_BARS_DAY:
            o0, c1 = _o(eth_bars[0]), _c(eth_bars[-1])
            if o0 > 0 and c1 > 0:
                eth_r = c1 / o0 - 1.0
        avg = None
        if btc_r is not None and eth_r is not None:
            avg = 0.5 * (btc_r + eth_r)
        elif btc_r is not None:
            avg = btc_r
        elif eth_r is not None:
            avg = eth_r

        a_l = (
            btc_r is not None
            and eth_r is not None
            and btc_r >= THR_A - 1e-15
            and eth_r >= THR_A - 1e-15
        )
        a_s = (
            btc_r is not None
            and eth_r is not None
            and btc_r <= -THR_A + 1e-15
            and eth_r <= -THR_A + 1e-15
        )
        c_l = (
            btc_r is not None
            and eth_r is not None
            and btc_r >= THR_C - 1e-15
            and eth_r >= THR_C - 1e-15
        )
        c_s = (
            btc_r is not None
            and eth_r is not None
            and btc_r <= -THR_C + 1e-15
            and eth_r <= -THR_C + 1e-15
        )
        if a_l:
            n_a_l += 1
        if a_s:
            n_a_s += 1
        if c_l:
            n_c_l += 1
        if c_s:
            n_c_s += 1

        rec = {
            "day": day,
            "src_bar": "1m",
            "btc_ret": None if btc_r is None else round(btc_r, 6),
            "eth_ret": None if eth_r is None else round(eth_r, 6),
            "avg_ret": None if avg is None else round(avg, 6),
            "btc_bars": len(btc_bars),
            "eth_bars": len(eth_bars),
            "A_both_long": int(a_l),
            "A_both_short": int(a_s),
            "C_both_long": int(c_l),
            "C_both_short": int(c_s),
        }
        rows_out.append(rec)
        lines.append(
            f"{day:<12} "
            f"{(btc_r * 100 if btc_r is not None else float('nan')):>8.2f} "
            f"{(eth_r * 100 if eth_r is not None else float('nan')):>8.2f} "
            f"{(avg * 100 if avg is not None else float('nan')):>8.2f} "
            f"{len(btc_bars):>5} {len(eth_bars):>5} "
            f"{'Y' if a_l else '.':>4} {'Y' if a_s else '.':>4} "
            f"{'Y' if c_l else '.':>4} {'Y' if c_s else '.':>4}"
        )

    summary = [
        "",
        f"bar=1m days={len(days)} "
        f"with_btc={sum(1 for r in rows_out if r['btc_ret'] is not None)} "
        f"with_eth={sum(1 for r in rows_out if r['eth_ret'] is not None)}",
        f"A both@1%: long_days={n_a_l} short_days={n_a_s}",
        f"C both@0.3%: long_days={n_c_l} short_days={n_c_s}",
    ]
    lines.extend(summary)

    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)

    text = "\n".join(lines) + "\n"
    OUT_TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT_CSV.name} + {OUT_TXT.name}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
