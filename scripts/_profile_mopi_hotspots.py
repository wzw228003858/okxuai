#!/usr/bin/env python3
"""Profile mopi BT hotspots on a 2-day window."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles
from okxuai.mopi_v33.candles_util import aggregate_4h_from_1h, slice_candles_window
from okxuai.mopi_v33 import intrabar as ib
from okxuai.mopi_v33.engine import run_backtest
from okxuai.mopi_v33.params import load_params

stats = {
    "slice_n": 0,
    "slice_ms": 0.0,
    "slice_rows": 0,
    "rl_n": 0,
    "rl_ms": 0.0,
    "re_n": 0,
    "re_ms": 0.0,
    "rw_n": 0,
    "rw_ms": 0.0,
    "fetch_n": 0,
    "fetch_ms": 0.0,
    "mtm_n": 0,
    "mtm_ms": 0.0,
    "adv_n": 0,
    "adv_ms": 0.0,
}

_orig_slice = ib._slice


def _slice_timed(rows, t0, t1):
    t = time.perf_counter()
    try:
        return _orig_slice(rows, t0, t1)
    finally:
        stats["slice_n"] += 1
        stats["slice_ms"] += (time.perf_counter() - t) * 1000
        stats["slice_rows"] += len(rows) if rows else 0


ib._slice = _slice_timed

_orig_fetch = ib.fetch_history_candles


def _fetch_timed(*a, **k):
    t = time.perf_counter()
    try:
        return _orig_fetch(*a, **k)
    finally:
        stats["fetch_n"] += 1
        stats["fetch_ms"] += (time.perf_counter() - t) * 1000


ib.fetch_history_candles = _fetch_timed

_rw = ib.AbsIntraResolver.rows_window
_rl = ib.AbsIntraResolver.resolve_limit_fill
_re = ib.AbsIntraResolver.resolve_exit


def rows_window(self, *a, **k):
    t = time.perf_counter()
    try:
        return _rw(self, *a, **k)
    finally:
        stats["rw_n"] += 1
        stats["rw_ms"] += (time.perf_counter() - t) * 1000


def resolve_limit_fill(self, *a, **k):
    t = time.perf_counter()
    try:
        return _rl(self, *a, **k)
    finally:
        stats["rl_n"] += 1
        stats["rl_ms"] += (time.perf_counter() - t) * 1000


def resolve_exit(self, *a, **k):
    t = time.perf_counter()
    try:
        return _re(self, *a, **k)
    finally:
        stats["re_n"] += 1
        stats["re_ms"] += (time.perf_counter() - t) * 1000


ib.AbsIntraResolver.rows_window = rows_window
ib.AbsIntraResolver.resolve_limit_fill = resolve_limit_fill
ib.AbsIntraResolver.resolve_exit = resolve_exit

from okxuai.mopi_v33 import engine as eng

_mtm = eng.MopiEngine._mtm_replay
_adv = eng.MopiEngine._adverse_px_window


def mtm_replay(self, *a, **k):
    t = time.perf_counter()
    try:
        return _mtm(self, *a, **k)
    finally:
        stats["mtm_n"] += 1
        stats["mtm_ms"] += (time.perf_counter() - t) * 1000


def adverse_px_window(self, *a, **k):
    t = time.perf_counter()
    try:
        return _adv(self, *a, **k)
    finally:
        stats["adv_n"] += 1
        stats["adv_ms"] += (time.perf_counter() - t) * 1000


eng.MopiEngine._mtm_replay = mtm_replay
eng.MopiEngine._adverse_px_window = adverse_px_window

p = load_params()
c1h, c1m, c4h = {}, {}, {}
start = 1788220800000  # 2026-09-01
end = start + 2 * 86400000
for inst in p.universe:
    c1h[inst] = load_stored_candles(inst, "1H") or []
    raw_1m = load_stored_candles(inst, "1m") or []
    c1m[inst] = slice_candles_window(raw_1m, start, end)
    raw4 = load_stored_candles(inst, "4H") or []
    c4h[inst] = raw4 if raw4 else aggregate_4h_from_1h(c1h[inst])
    print(f"loaded {inst} 1m={len(c1m[inst])}/{len(raw_1m)}", flush=True)

print("run 2d...", flush=True)
t0 = time.perf_counter()
res = run_backtest(
    start_ms=start,
    end_ms=end,
    candles_1h=c1h,
    candles_1m=c1m,
    candles_4h=c4h,
    params=p,
    offline=False,
)
wall = time.perf_counter() - t0
print(f"wall={wall:.2f}s equity={res.equity_end:.2f} entries={res.n_entries}", flush=True)
print(
    f"_slice n={stats['slice_n']} {stats['slice_ms']/1000:.2f}s "
    f"avg_rows={stats['slice_rows']/max(1,stats['slice_n']):.0f}",
    flush=True,
)
print(f"rows_window n={stats['rw_n']} {stats['rw_ms']/1000:.2f}s", flush=True)
print(f"resolve_limit n={stats['rl_n']} {stats['rl_ms']/1000:.2f}s", flush=True)
print(f"resolve_exit n={stats['re_n']} {stats['re_ms']/1000:.2f}s", flush=True)
print(f"mtm_replay n={stats['mtm_n']} {stats['mtm_ms']/1000:.2f}s", flush=True)
print(f"adverse_px n={stats['adv_n']} {stats['adv_ms']/1000:.2f}s", flush=True)
print(f"http_fetch n={stats['fetch_n']} {stats['fetch_ms']/1000:.2f}s", flush=True)
print("intra_by_bar", res.parity.get("intra_by_bar"), flush=True)
