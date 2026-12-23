#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Intra-bar TP/SL: hold-gate then fine timing.

Default ``BT_HOLD_GATE=1m``: each hold hour walks closed 1m (realtime-aligned);
1m touch (single-side or dual) → that minute 1s else 5s→15s→30s.

Opt-in ``BT_HOLD_GATE=1h``: 1H OHLC gate first; no touch → skip; any touch →
walk 60×1m for t_hit (coarser / more optimistic on trail).

Mid-hour entry hour always walks 1m (1H includes pre-entry). Entry fill price
is separate. Legacy full cascade via ``BT_INTRA_CASCADE=full``.
"""
from __future__ import annotations

import atexit
import bisect
import json
import os
import pickle
import struct
import threading
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import retest_F_live_now as bt
from okxuai.history import (
    candle_store_path,
    data_dir,
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

# Reload shortcut for this process. Same bars as _file_rows after the JSON parse.
# Invalid when the source file size or mtime changes. BT_INTRA_NO_COMPACT=1 skips it.
_COMPACT_MAGIC = b"BTK1"

# Default: dual-touch jumps straight to 1m (skip 30m/15m/5m HTTP).
CASCADE = ("1m",)
# Opt-in full ladder: BT_INTRA_CASCADE=full
CASCADE_FULL = ("30m", "15m", "5m", "1m")
# Holding gate: default 1m = walk closed 1m every hour; 1h = 1H OHLC gate.
# Read at call-time via _hold_gate_1h() so BT_HOLD_GATE can change per process.

# OKX real 1s starts BJ 2026-05-01 (Apr=fake flats; earlier=empty). Do not HTTP
# 1s before this to "backfill" 2025. Default BT_1S_MAX_AGE_DAYS off (was 100).
_1S_SINCE_DEFAULT = "2026-05-01"


def _1s_since_ms() -> int:
    raw = str(os.environ.get("BT_1S_SINCE") or _1S_SINCE_DEFAULT).strip()
    if raw.isdigit():
        return int(raw)
    try:
        dt = datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=bt.BJ)
        return int(dt.timestamp() * 1000)
    except Exception:
        dt = datetime(2026, 5, 1, tzinfo=bt.BJ)
        return int(dt.timestamp() * 1000)


def allow_1s_hist(t_ms: int) -> bool:
    """True = may load/fetch 1s at t_ms. Before BT_1S_SINCE: skip (no 2025 fill)."""
    t_ms = int(t_ms)
    if t_ms < _1s_since_ms():
        return False
    raw = os.environ.get("BT_1S_MAX_AGE_DAYS")
    if raw is None or str(raw).strip().lower() in ("", "0", "off", "none", "false"):
        return True
    try:
        days = int(str(raw).strip())
    except Exception:
        return True
    if days <= 0:
        return True
    age_ms = int(time.time() * 1000) - t_ms
    return age_ms <= days * 86_400_000


def submin_outside_1m(rows, hi: float, lo: float) -> bool:
    """True when a second bar is not inside that minute's 1m high/low."""
    hi = float(hi or 0)
    lo = float(lo or 0)
    if hi <= 0 or lo <= 0:
        return True
    pad_h = hi * (1.0 + 1e-8)
    pad_l = lo * (1.0 - 1e-8)
    saw = False
    for r in rows or []:
        try:
            h = float(r[2])
            l = float(r[3])
        except Exception:
            continue
        if h <= 0 or l <= 0:
            continue
        saw = True
        if h > pad_h or l < pad_l:
            return True
    return not saw


def _1s_is_fake_flat(rows) -> bool:
    closes = []
    for r in rows or []:
        try:
            closes.append(round(float(r[4]), 8))
        except Exception:
            continue
    if len(closes) < 100:
        return False
    return len(set(closes)) <= 1
# 1m touch (single or dual) → that minute 1s else 5s→15s→30s
SUB_MIN = ("1s", "5s", "15s", "30s")
BAR_MS = {
    "30m": 1_800_000,
    "15m": 900_000,
    "5m": 300_000,
    "1m": 60_000,
    "30s": 30_000,
    "15s": 15_000,
    "5s": 5_000,
    "1s": 1_000,
}


def _1s_shard_path(inst: str, hour_ts: int):
    """One hour of 1s, small file. Avoids rewriting a multi-month 1s JSON."""
    safe = str(inst).replace("-", "_").replace("/", "_")
    return data_dir() / "candles_1s" / safe / f"{int(hour_ts)}.json"


def load_1s_hour_shard(inst: str, hour_ts: int) -> list | None:
    path = _1s_shard_path(inst, hour_ts)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    out: list = []
    for r in raw or []:
        try:
            out.append(
                (int(float(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            )
        except Exception:
            continue
    return out


def save_1s_hour_shard(inst: str, hour_ts: int, rows) -> bool:
    """Merge any fetched 1s rows into the hour shard on disk (哪怕只有几根也落盘)."""
    if not rows:
        return False
    path = _1s_shard_path(inst, hour_ts)
    compact: list[list[str]] = []
    for r in rows:
        try:
            if isinstance(r, tuple):
                compact.append(
                    [str(int(r[0])), str(r[1]), str(r[2]), str(r[3]), str(r[4])]
                )
            else:
                compact.append(
                    [
                        str(int(float(r[0]))),
                        str(r[1]),
                        str(r[2]),
                        str(r[3]),
                        str(r[4]),
                    ]
                )
        except Exception:
            continue
    if not compact:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        disk: list[list[str]] = []
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    disk = raw
            except Exception:
                disk = []
        merged = merge_by_ts(disk, compact)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()
    return True


def _hold_gate_1h() -> bool:
    """True = 1H OHLC gate (default); False = walk closed 1m every hold hour."""
    raw = str(os.environ.get("BT_HOLD_GATE") or "1m").strip().lower()
    # Explicit 1m/realtime opts into minute walk; anything else (incl. unset) → 1h.
    return raw not in {"1m", "min", "minute", "realtime", "rt"}


def _cascade_bars() -> tuple[str, ...]:
    """Which coarse bars to walk on dual-touch.

    Default / ``1m`` / ``on`` → **only 1m** (skip 30m/15m/5m).
    ``full`` → legacy 30m→15m→5m→1m.
    ``5m`` / ``15m`` / ``30m`` → prefix of full ladder ending at that bar.
    ``1h`` / ``off`` → no fine drill.
    Comma list e.g. ``15m,5m,1m`` → those bars in full-ladder order.
    """
    raw = str(os.environ.get("BT_INTRA_CASCADE") or "").strip().lower()
    if not raw or raw in {"1", "on", "true", "yes", "1m", "direct"}:
        return CASCADE
    if raw in {"full", "legacy"}:
        return CASCADE_FULL
    if raw in {"1h", "hour", "off", "none", "0"}:
        return ()
    order = list(CASCADE_FULL)
    if raw in order:
        # e.g. 5m → 30m,15m,5m (research truncate of full ladder)
        return tuple(order[: order.index(raw) + 1])
    parts = [p.strip() for p in raw.split(",") if p.strip() in order]
    if parts:
        return tuple(b for b in order if b in set(parts))
    return CASCADE


def _submin_enabled() -> bool:
    v = str(os.environ.get("BT_INTRA_NO_SUBMIN") or "").strip().lower()
    return v not in {"1", "true", "yes", "on"}


def _merge_rows(a: list[list[str]], b: list[list[str]]) -> list[list[str]]:
    by: dict[int, list[str]] = {}
    for r in a + b:
        try:
            by[int(float(r[0]))] = r
        except Exception:
            continue
    return [by[k] for k in sorted(by)]


def _px_ret(entry: float, fill: float, *, side: str = "short") -> float:
    if entry <= 0:
        return 0.0
    if str(side or "short").lower() == "long":
        return (fill - entry) / entry
    return (entry - fill) / entry


def _bar_adverse_px(is_long: bool, o: float, h: float, l: float) -> float:
    """Worst printable on this bar (long=min(o,l), short=max(o,h))."""
    if is_long:
        cand = [x for x in (float(o or 0.0), float(l or 0.0)) if x > 0]
        return min(cand) if cand else 0.0
    cand = [x for x in (float(o or 0.0), float(h or 0.0)) if x > 0]
    return max(cand) if cand else 0.0


def _pessimistic_stop_px(is_long: bool, trig: float, o: float, h: float, l: float) -> float:
    """Unclear intra-bar path: fill at adverse extreme, never better than trigger."""
    adv = _bar_adverse_px(is_long, o, h, l)
    trig_f = float(trig or 0.0)
    if adv <= 0:
        return trig_f
    if is_long:
        if trig_f > 0:
            return min(adv, trig_f)
        return adv
    return max(adv, trig_f)


def _stop_fill_px(
    is_long: bool,
    trig: float,
    o: float,
    h: float,
    l: float,
    *,
    bar_ms: int,
    open_through: bool,
) -> float:
    """Live-like stop: known price, not the bar's worst wick.

    Open already through → fill open (gap is a real print).
    Wick touch → fill trigger (exchange SL/trail price). Do not use 1m high/low:
    that understates live (fill near trigger, not the minute extreme).
    """
    o_f = float(o or 0.0)
    trig_f = float(trig or 0.0)
    if open_through:
        return o_f if o_f > 0 else trig_f
    return trig_f if trig_f > 0 else o_f


def _first_clear_touch(
    rows: list[list[str]],
    *,
    entry: float,
    entry_ts: int,
    tp: float,
    sl: float,
    on_dual: str = "ambiguous",
    tp_slip: float = 0.0,
    sl_slip: float = 0.0,
    tp_through: float = 0.0,
    liq_lever: float = 0.0,
    tp_on_close: bool = True,
    near_tp_frac: float = 0.0,
    near_tp_wait_ms: int = 0,
    bar_ms: int = 60_000,
    miss_tp: list[int] | None = None,
    side: str = "short",
    trail_floor: float | None = None,
    trail_arm: float = 0.0,
    trail_gap: float = 0.0,
    peak_ret: float = 0.0,
    peak_out: list[float] | None = None,
) -> tuple[int, float, str] | str | None:
    """Walk bars in time. Open is known at bar start (no look-ahead).

    on_dual:
      ambiguous — return ("ambiguous", t) so caller drills finer
      skip — 30s/1s: both wicks in one bar is not a real OCO; skip bar

    Dynamic trail (trail_arm>0): peak ratchets AFTER each bar's exit checks
    (conservative: same-bar arm→giveback waits until next bar). peak_out[0]
    holds end-of-walk / pre-exit peak.
    """
    is_long = str(side or "short").lower() == "long"
    arm = max(0.0, float(trail_arm or 0.0))
    gap = max(0.0, float(trail_gap or 0.0))
    peak = max(0.0, float(peak_ret or 0.0))
    dyn_trail = arm > 0
    tf = float(trail_floor) if trail_floor is not None else None
    if tf is not None and tf < 0:
        tf = None
    if dyn_trail and peak >= arm:
        tf = max(0.0, peak - gap)

    def _trail_px() -> float | None:
        nonlocal tf
        if dyn_trail:
            tf = max(0.0, peak - gap) if peak >= arm else None
        if tf is None:
            return None
        return entry * (1.0 + float(tf)) if is_long else entry * (1.0 - float(tf))

    if is_long:
        tp_trig = entry * (1.0 + tp) if tp > 0 else None
        sl_px = entry * (1.0 - sl) if sl > 0 else None
        liq_px = entry * (1.0 - 1.0 / liq_lever) if liq_lever > 0 else None
        tp_need = (
            tp_trig * (1.0 + float(tp_through)) if tp_trig is not None else None
        )

        def sl_fill(px: float) -> tuple[float, str]:
            return _px_ret(entry, px * (1.0 - float(sl_slip)), side="long"), "sl"

        def trail_fill(tpx: float) -> tuple[float, str]:
            return _px_ret(entry, float(tpx) * (1.0 - float(sl_slip)), side="long"), "trail"

        def tp_fill(px: float) -> tuple[float, str]:
            return _px_ret(entry, px * (1.0 - float(tp_slip)), side="long"), "tp"

        near_px = (
            entry * (1.0 + float(tp) * float(near_tp_frac))
            if tp > 0 and float(near_tp_frac) > 0
            else None
        )
    else:
        tp_trig = entry * (1.0 - tp) if tp > 0 else None
        sl_px = entry * (1.0 + sl) if sl > 0 else None
        liq_px = entry * (1.0 + 1.0 / liq_lever) if liq_lever > 0 else None
        tp_need = (
            tp_trig * (1.0 - float(tp_through)) if tp_trig is not None else None
        )

        def sl_fill(px: float) -> tuple[float, str]:
            return _px_ret(entry, px * (1.0 + float(sl_slip)), side="short"), "sl"

        def trail_fill(tpx: float) -> tuple[float, str]:
            return _px_ret(entry, float(tpx) * (1.0 + float(sl_slip)), side="short"), "trail"

        def tp_fill(px: float) -> tuple[float, str]:
            return _px_ret(entry, px * (1.0 + float(tp_slip)), side="short"), "tp"

        near_px = (
            entry * (1.0 - float(tp) * float(near_tp_frac))
            if tp > 0 and float(near_tp_frac) > 0
            else None
        )

    wait_ms = int(near_tp_wait_ms or 0)
    need_bars = max(1, wait_ms // 60_000) if wait_ms > 0 else 0
    near_n = 0

    def _finish(hit):
        if peak_out is not None:
            peak_out[0] = float(peak)
        return hit

    for r in rows:
        try:
            t = int(float(r[0]))
        except Exception:
            continue
        if t < int(entry_ts):
            continue
        try:
            o = float(r[1])
            h = float(r[2])
            l = float(r[3])
            c = float(r[4]) if len(r) > 4 else o
        except Exception:
            continue
        tpx = _trail_px()
        ms = int(bar_ms)
        if is_long:
            if liq_px is not None and o <= liq_px:
                fill = _stop_fill_px(True, float(liq_px), o, h, l, bar_ms=ms, open_through=True)
                return _finish((t, _px_ret(entry, float(fill), side="long"), "liq"))
            if sl_px is not None and o <= sl_px:
                ret, reason = sl_fill(
                    _stop_fill_px(True, float(sl_px), o, h, l, bar_ms=ms, open_through=True)
                )
                return _finish((t, ret, reason))
            if tpx is not None and o <= tpx:
                ret, reason = trail_fill(
                    _stop_fill_px(True, float(tpx), o, h, l, bar_ms=ms, open_through=True)
                )
                return _finish((t, ret, reason))
            if tp_trig is not None and o >= tp_trig:
                ret, reason = tp_fill(float(tp_trig))
                return _finish((t, ret, reason))
            hit_sl = sl_px is not None and l <= sl_px
            hit_trail = tpx is not None and l <= tpx
            if tp_on_close:
                hit_tp = tp_need is not None and c >= tp_need
            else:
                hit_tp = tp_need is not None and h >= tp_need
            wick_tp = tp_trig is not None and h >= tp_trig
            if hit_sl and hit_tp:
                if on_dual != "skip":
                    return _finish(("ambiguous", t))
            elif hit_trail and hit_tp:
                if on_dual != "skip":
                    return _finish(("ambiguous", t))
            elif hit_sl:
                ret, reason = sl_fill(
                    _stop_fill_px(True, float(sl_px), o, h, l, bar_ms=ms, open_through=False)
                )
                return _finish((t, ret, reason))
            elif hit_trail:
                ret, reason = trail_fill(
                    _stop_fill_px(True, float(tpx), o, h, l, bar_ms=ms, open_through=False)
                )
                return _finish((t, ret, reason))
            elif hit_tp:
                ret, reason = tp_fill(tp_trig)
                return _finish((t, ret, reason))
            else:
                if wick_tp and not hit_tp and miss_tp is not None:
                    miss_tp[0] += 1
                if near_px is not None and need_bars > 0 and c > 0:
                    if c >= near_px:
                        near_n += 1
                        if near_n >= need_bars:
                            fill = c * (1.0 - float(tp_slip))
                            return _finish(
                                (t, _px_ret(entry, fill, side="long"), "near_tp")
                            )
                    else:
                        near_n = 0
            if entry > 0:
                peak = max(peak, (h - entry) / entry)
            continue
        # short
        if liq_px is not None and o >= liq_px:
            fill = _stop_fill_px(False, float(liq_px), o, h, l, bar_ms=ms, open_through=True)
            return _finish((t, _px_ret(entry, float(fill), side="short"), "liq"))
        if sl_px is not None and o >= sl_px:
            ret, reason = sl_fill(
                _stop_fill_px(False, float(sl_px), o, h, l, bar_ms=ms, open_through=True)
            )
            return _finish((t, ret, reason))
        if tpx is not None and o >= tpx:
            ret, reason = trail_fill(
                _stop_fill_px(False, float(tpx), o, h, l, bar_ms=ms, open_through=True)
            )
            return _finish((t, ret, reason))
        if tp_trig is not None and o <= tp_trig:
            ret, reason = tp_fill(float(tp_trig))
            return _finish((t, ret, reason))
        hit_sl = sl_px is not None and h >= sl_px
        hit_trail = tpx is not None and h >= tpx
        if tp_on_close:
            hit_tp = tp_need is not None and c <= tp_need
        else:
            hit_tp = tp_need is not None and l <= tp_need
        wick_tp = tp_trig is not None and l <= tp_trig
        if hit_sl and hit_tp:
            if on_dual != "skip":
                return _finish(("ambiguous", t))
        elif hit_trail and hit_tp:
            if on_dual != "skip":
                return _finish(("ambiguous", t))
        elif hit_sl:
            ret, reason = sl_fill(
                _stop_fill_px(False, float(sl_px), o, h, l, bar_ms=ms, open_through=False)
            )
            return _finish((t, ret, reason))
        elif hit_trail:
            ret, reason = trail_fill(
                _stop_fill_px(False, float(tpx), o, h, l, bar_ms=ms, open_through=False)
            )
            return _finish((t, ret, reason))
        elif hit_tp:
            ret, reason = tp_fill(tp_trig)
            return _finish((t, ret, reason))
        else:
            if wick_tp and not hit_tp and miss_tp is not None:
                miss_tp[0] += 1
            if near_px is not None and need_bars > 0 and c > 0:
                if c <= near_px:
                    near_n += 1
                    if near_n >= need_bars:
                        fill = c * (1.0 + float(tp_slip))
                        return _finish(
                            (t, _px_ret(entry, fill, side="short"), "near_tp")
                        )
                else:
                    near_n = 0
        if entry > 0:
            peak = max(peak, (entry - l) / entry)

    if peak_out is not None:
        peak_out[0] = float(peak)
    return None

def _is_amb(hit) -> int | None:
    if isinstance(hit, tuple) and len(hit) == 2 and hit[0] == "ambiguous":
        return int(hit[1])
    return None


def _slice_ts(rows: list[list[str]], t0: int, t1: int) -> list[list[str]]:
    if not rows:
        return []
    ts0 = int(float(rows[0][0]))
    ts1 = int(float(rows[-1][0]))
    if ts1 < t0 or ts0 >= t1:
        return []
    keys = [int(float(r[0])) for r in rows]
    i0 = bisect.bisect_left(keys, t0)
    i1 = bisect.bisect_left(keys, t1)
    return rows[i0:i1]


def _compact_cache_path(src: Path) -> Path:
    return src.parent.parent / "candles_btcache" / (src.name + ".pkl")


def _read_compact_cache(src: Path, keep_from: int) -> list | None:
    """Return the already-parsed window, or None when the source file changed."""
    if os.environ.get("BT_INTRA_NO_COMPACT", "").strip() in {"1", "true", "True"}:
        return None
    if not src.is_file():
        return None
    side = _compact_cache_path(src)
    if not side.is_file():
        return None
    try:
        st = src.stat()
        with side.open("rb") as f:
            if f.read(4) != _COMPACT_MAGIC:
                return None
            kf, mtime_ns, size = struct.unpack("<qqq", f.read(24))
            if int(kf) != int(keep_from) or int(mtime_ns) != int(st.st_mtime_ns) or int(size) != int(st.st_size):
                return None
            rows = pickle.load(f)
        if not isinstance(rows, list):
            return None
        return rows
    except Exception:
        return None


def _write_compact_cache(src: Path, keep_from: int, st, rows: list) -> None:
    if os.environ.get("BT_INTRA_NO_COMPACT", "").strip() in {"1", "true", "True"}:
        return
    side = _compact_cache_path(src)
    tmp = side.with_suffix(side.suffix + f".{os.getpid()}.tmp")
    try:
        side.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open("wb") as f:
            f.write(_COMPACT_MAGIC)
            f.write(struct.pack("<qqq", int(keep_from), int(st.st_mtime_ns), int(st.st_size)))
            pickle.dump(rows, f, protocol=4)
        os.replace(tmp, side)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


class IntraBarResolver:
    """Per-process cache; disk-backed via okxuai.history store."""

    def __init__(
        self,
        *,
        pause: float = 0.02,
        http_workers: int = 4,
        offline: bool = False,
        keep_from_ms: int = 0,
        keep_to_ms: int = 0,
    ) -> None:
        self._mem: dict[tuple, list[list[str]] | None] = {}
        self._files: dict[tuple[str, str], list[list[str]]] = {}
        self._ts: dict[tuple[str, str], list[int]] = {}
        self._loaded: set[tuple[str, str]] = set()
        self._dirty: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self.pause = float(pause)
        self.http_workers = max(1, int(http_workers))
        self.offline = bool(offline)
        self.keep_from_ms = int(keep_from_ms or 0)
        self.keep_to_ms = int(keep_to_ms or 0)
        self.last_bar = ""  # "1s" = walk 1s last-proxy (close/OHLC of that second)
        self.n_1s_hit = 0
        self.n_1s_miss = 0
        self._1s_fail_n: dict[str, int] = {}
        self._http = ThreadPoolExecutor(max_workers=self.http_workers)
        self.n_fetch = 0
        self.n_disk = 0
        self.n_fail = 0
        self.n_resolve = 0
        self.n_fallback = 0
        self.n_dual_sl = 0
        self.n_tp_miss = 0
        self.n_by_bar: dict[str, int] = {b: 0 for b in (*CASCADE_FULL, *SUB_MIN)}
        self._bar_unsupported: set = set()
        # last_px_1s memo: (inst, grain_ms, bucket) -> px  (same causal mark)
        self._last_px_cache: dict[tuple, float] = {}
        # HTTP once per (inst,bar,day) or (inst,bar,hour for 1s) — never re-pull
        self._range_done: set[tuple] = set()
        self._http_done: set[tuple] = set()
        # Live-like fills (shorts): adverse slip + TP must trade through
        self.tp_slip = 0.0005
        self.sl_slip = 0.0005
        self.tp_through = 0.0005
        self.liq_lever = 5.0
        self.tp_on_close = False
        self.near_tp_frac = 0.0
        self.near_tp_wait_ms = 0
        # RAM caps (year BT touches many inst×bar; unbounded _mem OOMs)
        self.max_mem_keys = int(os.environ.get("BT_INTRA_MAX_MEM", "4000") or 4000)
        self.max_file_keys = int(os.environ.get("BT_INTRA_MAX_FILES", "32") or 32)
        self._mem_order: list = []
        self._file_order: list = []
        atexit.register(self.flush)

    def drop_cache(self) -> None:
        """Release candle caches (call between jobs / daily on long BT)."""
        self.flush()
        with self._lock:
            self._mem.clear()
            self._files.clear()
            self._ts.clear()
            self._loaded.clear()
            self._mem_order.clear()
            self._file_order.clear()
            self._last_px_cache.clear()

    @staticmethod
    def _rows_for_disk(rows) -> list[list[str]]:
        out: list[list[str]] = []
        for r in rows or []:
            try:
                if isinstance(r, tuple):
                    out.append([str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4])])
                else:
                    out.append([str(x) for x in r[:5]])
            except Exception:
                continue
        return out

    def _persist_key(self, key: tuple[str, str], rows) -> None:
        """Merge in-memory rows into disk; never wipe bars outside keep_from_ms window.

        HTTP 拉到的细 K **一律落盘**。`BT_INTRA_NO_PERSIST` 已废（忽略）；
        `save_stored_candles` 在文件锁内再与磁盘合并，多进程也不会互相盖掉。
        """
        if self.offline or not rows:
            return
        inst, bar = key
        try:
            # save_stored_candles merges with on-disk under lock — pass only new rows.
            save_stored_candles(inst, bar, self._rows_for_disk(rows))
        except Exception:
            pass

    def _touch_mem(self, key) -> None:
        od = self._mem_order
        try:
            od.remove(key)
        except ValueError:
            pass
        od.append(key)
        lim = max(64, int(self.max_mem_keys or 4000))
        while len(od) > lim:
            old = od.pop(0)
            self._mem.pop(old, None)

    def _touch_file(self, key) -> None:
        od = self._file_order
        try:
            od.remove(key)
        except ValueError:
            pass
        od.append(key)
        lim = max(4, int(self.max_file_keys or 32))
        # Never evict BTC/ETH/SOL fine bars — reloading 30MB JSON each poll kills speed.
        _pin = {
            "BTC-USDT-SWAP",
            "ETH-USDT-SWAP",
            "SOL-USDT-SWAP",
        }
        to_flush: list[tuple[tuple[str, str], list]] = []
        while len(od) > lim:
            # Prefer evicting non-pinned; if all pinned, stop (allow over lim).
            evict_i = None
            for i, old in enumerate(od):
                if old[0] not in _pin:
                    evict_i = i
                    break
            if evict_i is None:
                break
            old = od.pop(evict_i)
            rows = self._files.pop(old, None)
            if old in self._dirty and rows:
                self._dirty.discard(old)
                to_flush.append((old, rows))
            self._ts.pop(old, None)
            self._loaded.discard(old)
            # drop hour/window mem for that inst/bar
            pref = (old[0], old[1])
            dead = [k for k in self._mem if isinstance(k, tuple) and len(k) >= 2 and k[0] == pref[0] and k[1] == pref[1]]
            for k in dead:
                self._mem.pop(k, None)
                try:
                    self._mem_order.remove(k)
                except ValueError:
                    pass
        # Persist under lock is OK: file lock in save_stored_candles; avoids re-HTTP
        for fk, frows in to_flush:
            self._persist_key(fk, frows)

    def _touch_kw(self) -> dict:
        return {
            "tp_slip": float(self.tp_slip),
            "sl_slip": float(self.sl_slip),
            "tp_through": float(self.tp_through),
            "liq_lever": float(self.liq_lever),
            "tp_on_close": bool(self.tp_on_close),
            "near_tp_frac": float(self.near_tp_frac),
            "near_tp_wait_ms": int(self.near_tp_wait_ms),
        }

    def flush(self) -> None:
        if self.offline:
            return
        with self._lock:
            dirty = list(self._dirty)
            files = {k: self._files.get(k) for k in dirty}
            self._dirty.clear()
        for key in dirty:
            rows = files.get(key)
            if not rows:
                continue
            self._persist_key(key, rows)

    def _file_rows(self, inst: str, bar: str) -> list:
        """Load disk once into compact _files; do NOT pre-bucket all hours into _mem."""
        key = (inst, bar)
        with self._lock:
            if key in self._loaded:
                self._touch_file(key)
                return self._files.get(key) or []
        keep = int(self.keep_from_ms or 0)
        src = candle_store_path(inst, bar)
        compact = _read_compact_cache(src, keep)
        if compact is None:
            try:
                st_before = src.stat() if src.is_file() else None
            except OSError:
                st_before = None
            try:
                stored = load_stored_candles(inst, bar)
            except Exception:
                stored = []
            compact = []
            for r in stored:
                try:
                    ts = int(float(r[0]))
                    o = float(r[1])
                    hh = float(r[2])
                    ll = float(r[3])
                    c = float(r[4])
                except Exception:
                    continue
                if keep > 0 and ts < keep:
                    continue
                compact.append((ts, o, hh, ll, c))
            del stored
            if st_before is not None:
                try:
                    st_after = src.stat()
                except OSError:
                    st_after = None
                if (
                    st_after is not None
                    and st_after.st_mtime_ns == st_before.st_mtime_ns
                    and st_after.st_size == st_before.st_size
                ):
                    _write_compact_cache(src, keep, st_before, compact)
        with self._lock:
            self._files[key] = compact
            self._ts[key] = [r[0] for r in compact]
            self._loaded.add(key)
            self._touch_file(key)
        return compact


    def _bj_day_bounds(self, hour_ts: int) -> tuple[int, int]:
        """BJ calendar day [day0, day1) containing hour_ts."""
        dt = datetime.fromtimestamp(int(hour_ts) / 1000.0, tz=bt.BJ)
        day0 = int(
            datetime(dt.year, dt.month, dt.day, tzinfo=bt.BJ).timestamp() * 1000
        )
        return day0, day0 + bt.DAY_MS

    def ensure_bar_day(self, inst: str, bar: str, hour_ts: int) -> None:
        """缺就一次拉齐该 BJ 日（1s=整小时），已拉过不再 HTTP。"""
        if (
            self.offline
            or bar in self._bar_unsupported
            or (inst, bar) in self._bar_unsupported
        ):
            return
        hour_ts = int(hour_ts)
        if bar == "1s":
            self._ensure_1s_hour(inst, hour_ts)
            return
        day0, day1 = self._bj_day_bounds(hour_ts)
        t0 = max(day0, int(self.keep_from_ms or 0) or day0)
        t1 = day1
        if int(self.keep_to_ms or 0) > 0:
            t1 = min(day1, int(self.keep_to_ms) + bt.HOUR_MS)
        if t1 <= t0:
            return
        rk = (inst, bar, t0, t1)
        with self._lock:
            if rk in self._range_done:
                return
            self._range_done.add(rk)
        ms = BAR_MS.get(bar, 60_000)
        expect = max(1, (t1 - t0) // ms)
        series = self._file_rows(inst, bar)
        have = 0
        if series:
            ts_list = self._ts.get((inst, bar)) or [int(r[0]) for r in series]
            i0 = bisect.bisect_left(ts_list, t0)
            i1 = bisect.bisect_left(ts_list, t1)
            have = i1 - i0
        cover = float(os.environ.get("BT_DAY_COVER") or 0.90)
        if have >= expect * cover:
            return
        pages = min(80, max(2, (expect + 299) // 300 + 2))
        t_fetch = time.time()
        try:
            fetched = fetch_history_candles(
                inst,
                bar,
                after_ms=t0 - ms,
                before_ms=t1,
                limit=300,
                pause=self.pause,
                max_pages=pages,
                max_retries=3,
            )
        except Exception as e:
            msg = str(e).lower()
            if "invalid bar" in msg or "unknown bar" in msg:
                self._bar_unsupported.add((inst, bar))
            with self._lock:
                self.n_fail += 1
            print(f"  [intrabar] day fail {inst} {bar}: {e}", flush=True)
            return
        fetched_rows = [
            r for r in (fetched or []) if t0 - ms <= int(float(r[0])) < t1
        ]
        if not fetched_rows:
            print(
                f"  [intrabar] day empty {inst} {bar} {have}/{expect} "
                f"({time.time() - t_fetch:.1f}s)",
                flush=True,
            )
            return
        fkey = (inst, bar)
        with self._lock:
            merged = _merge_rows(
                self._rows_for_disk(self._files.get(fkey) or series or []),
                fetched_rows,
            )
            compact = []
            for r in merged:
                try:
                    compact.append(
                        (
                            int(float(r[0])),
                            float(r[1]),
                            float(r[2]),
                            float(r[3]),
                            float(r[4]),
                        )
                    )
                except Exception:
                    continue
            keep = int(self.keep_from_ms or 0)
            if keep > 0:
                compact = [r for r in compact if r[0] >= keep]
            self._files[fkey] = compact
            self._ts[fkey] = [r[0] for r in compact]
            self._loaded.add(fkey)
            self._touch_file(fkey)
            self.n_fetch += 1
            persist_rows = compact
        self._persist_key(fkey, persist_rows)
        with self._lock:
            self._dirty.discard(fkey)
        ts_list = self._ts.get(fkey) or []
        i0 = bisect.bisect_left(ts_list, t0)
        i1 = bisect.bisect_left(ts_list, t1)
        print(
            f"  [intrabar] day OK {inst} {bar} {i1 - i0}/{expect} "
            f"fetched={len(fetched_rows)} ({time.time() - t_fetch:.1f}s)",
            flush=True,
        )

    def _ensure_1s_hour(self, inst: str, hour_ts: int) -> None:
        hour_ts = (int(hour_ts) // bt.HOUR_MS) * bt.HOUR_MS
        if not allow_1s_hist(hour_ts):
            return
        hk = (inst, "1s", hour_ts)
        with self._lock:
            if hk in self._http_done:
                return
            self._http_done.add(hk)
        shard = load_1s_hour_shard(inst, hour_ts)
        if shard and _1s_is_fake_flat(shard):
            shard = None
        if shard and len(shard) >= 1_800:
            with self._lock:
                self.n_disk += 1
                self._mem[(inst, "1s", hour_ts)] = shard
                self._touch_mem((inst, "1s", hour_ts))
            return
        if self.offline:
            return
        t0, t1 = hour_ts, hour_ts + bt.HOUR_MS
        try:
            fetched = fetch_history_candles(
                inst,
                "1s",
                after_ms=t0,
                before_ms=t1,
                limit=300,
                pause=0.02,
                max_pages=16,
                max_retries=3,
            )
        except Exception as e:
            with self._lock:
                self.n_fail += 1
                self._1s_fail_n[inst] = self._1s_fail_n.get(inst, 0) + 1
            if self.n_fail <= 5 or self.n_fail % 25 == 0:
                print(f"  [intrabar] 1s hour fail {inst}@{hour_ts}: {e}", flush=True)
            return
        rows = [r for r in (fetched or []) if t0 <= int(float(r[0])) < t1]
        if rows and _1s_is_fake_flat(rows):
            rows = []
        if rows:
            save_1s_hour_shard(inst, hour_ts, rows)
            with self._lock:
                self.n_fetch += 1
                self._mem[(inst, "1s", hour_ts)] = rows
                self._touch_mem((inst, "1s", hour_ts))

    def _hour_rows(
        self, inst: str, bar: str, hour_ts: int, *, fetch: bool = True
    ) -> list | None:
        key = (inst, bar, int(hour_ts))
        with self._lock:
            if key in self._mem:
                self._touch_mem(key)
                return self._mem[key]
        t0 = int(hour_ts)
        t1 = t0 + bt.HOUR_MS
        if bar == "1s" and not allow_1s_hist(t0):
            with self._lock:
                self._mem[key] = None
                self._touch_mem(key)
            return None
        if fetch and (not self.offline or bar == "1s"):
            try:
                self.ensure_bar_day(inst, bar, t0)
            except Exception as e:
                print(f"  [intrabar] ensure fail {inst} {bar}: {e}", flush=True)
        if bar == "1s":
            shard = load_1s_hour_shard(inst, t0)
            if shard and _1s_is_fake_flat(shard):
                shard = None
            if not shard:
                with self._lock:
                    shard = self._mem.get(key)
            if shard:
                with self._lock:
                    self.n_disk += 1
                    self._mem[key] = shard
                    self._touch_mem(key)
                return shard
            with self._lock:
                self._mem[key] = None
                self._touch_mem(key)
            return None
        series = self._file_rows(inst, bar)
        rows: list = []
        if series:
            if series and isinstance(series[0], tuple):
                ts_list = self._ts.get((inst, bar)) or [int(r[0]) for r in series]
                i0 = bisect.bisect_left(ts_list, t0)
                i1 = bisect.bisect_left(ts_list, t1)
                rows = series[i0:i1]
            else:
                rows = _slice_ts(series, t0, t1)
        if rows:
            with self._lock:
                self.n_disk += 1
                self._mem[key] = rows
                self._touch_mem(key)
            return rows
        with self._lock:
            self._mem[key] = None
            self._touch_mem(key)
        return None

    def prefetch_hour(self, insts: list[str], hour_ts: int, bar: str = "1m") -> None:
        """Warm 1m hour cache. Offline: disk only, no HTTP."""
        uniq = [i for i in dict.fromkeys(insts) if i]
        if not uniq:
            return
        if self.offline:
            for inst in uniq:
                self._hour_rows(inst, bar, int(hour_ts), fetch=False)
            return
        futs = [self._http.submit(self._hour_rows, inst, bar, int(hour_ts)) for inst in uniq]
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception:
                pass


    def _window_rows(
        self, inst: str, bar: str, t0: int, t1: int, *, fetch: bool = True
    ) -> list[list[str]] | None:
        """Slice from day/hour cache. Never short-window re-HTTP the same bars."""
        if bar in self._bar_unsupported or (inst, bar) in self._bar_unsupported:
            return None
        t0, t1 = int(t0), int(t1)
        if bar == "1s" and not allow_1s_hist(t0):
            return None
        key = (inst, bar, t0, t1)
        with self._lock:
            if key in self._mem:
                return self._mem[key]
        h0 = (t0 // bt.HOUR_MS) * bt.HOUR_MS
        if fetch and (not self.offline or bar == "1s"):
            try:
                self.ensure_bar_day(inst, bar, h0)
            except Exception:
                pass
        if bar == "1s":
            hour = self._hour_rows(inst, "1s", h0, fetch=False) or []
            rows = _slice_ts(hour, t0, t1)
        else:
            stored = self._file_rows(inst, bar)
            rows = _slice_ts(stored, t0, t1)
        if not rows:
            # Only cache misses after a fetch attempt. A fetch=False miss must not
            # poison a later fetch=True (day_open / majors 1m) into skipping HTTP.
            if fetch:
                with self._lock:
                    self._mem[key] = None
            return None
        rows = sorted(rows, key=lambda r: int(float(r[0])))
        with self._lock:
            self.n_disk += 1
            self._mem[key] = rows
        return rows

    def _resolve_subminute(
        self,
        inst: str,
        minute_ts: int,
        *,
        entry: float,
        entry_ts: int,
        tp: float,
        sl: float,
        t_lo: int,
        t_hi: int,
        side: str = "short",
        trail_floor: float | None = None,
        trail_arm: float = 0.0,
        trail_gap: float = 0.0,
        peak_ret: float = 0.0,
        peak_out: list[float] | None = None,
    ) -> tuple[int, float, str, str] | None:
        minute_ts = (int(minute_ts) // 60_000) * 60_000
        w1 = minute_ts + 60_000
        ref_hi = 0.0
        ref_lo = 0.0
        hour_ts = (minute_ts // bt.HOUR_MS) * bt.HOUR_MS
        for r in self._hour_rows(inst, "1m", hour_ts, fetch=not self.offline) or []:
            try:
                if int(float(r[0])) == minute_ts:
                    ref_hi = float(r[2])
                    ref_lo = float(r[3])
                    break
            except Exception:
                continue
        for bar in SUB_MIN:
            if bar == "1s" and not allow_1s_hist(minute_ts):
                continue
            rows = self._window_rows(
                inst, bar, minute_ts, w1, fetch=not self.offline
            )
            if not rows:
                continue
            if ref_hi > 0 and ref_lo > 0 and submin_outside_1m(rows, ref_hi, ref_lo):
                seen = getattr(self, "_sec_drop_seen", None)
                if seen is None:
                    seen = set()
                    self._sec_drop_seen = seen
                key = (inst, bar)
                if key not in seen:
                    seen.add(key)
                    print(
                        f"  [intrabar] drop {bar} {inst} outside 1m "
                        f"hi={ref_hi} lo={ref_lo} @{minute_ts}",
                        flush=True,
                    )
                continue
            miss = [0]
            ms = BAR_MS.get(bar, 1_000)
            _p0 = max(0.0, float(peak_ret or 0.0))
            _box = peak_out if peak_out is not None else [_p0]
            hit = _first_clear_touch(
                rows,
                entry=entry,
                entry_ts=entry_ts,
                tp=tp,
                sl=sl,
                on_dual="skip",
                bar_ms=ms,
                miss_tp=miss,
                side=side,
                trail_floor=trail_floor,
                trail_arm=float(trail_arm or 0.0),
                trail_gap=float(trail_gap or 0.0),
                peak_ret=_p0,
                peak_out=_box,
                **self._touch_kw(),
            )
            self.n_tp_miss += miss[0]
            if _is_amb(hit) is not None or hit is None:
                continue
            t, ret, reason = hit
            if not (t_lo <= int(t) < t_hi):
                continue
            self.n_by_bar[bar] = self.n_by_bar.get(bar, 0) + 1
            return int(t), float(ret), str(reason), bar
        return None

    def _refine_1m_to_submin(
        self,
        inst: str,
        minute_ts: int,
        *,
        entry: float,
        entry_ts: int,
        tp: float,
        sl: float,
        t_lo: int,
        t_hi: int,
        side: str,
        trail_floor: float | None,
        trail_arm: float,
        trail_gap: float,
        peak_ret: float,
        peak_out: list[float] | None,
        fallback: tuple[int, float, str, str],
    ) -> tuple[int, float, str, str]:
        """1m gate said this minute hit — time it on 1s (else 5s→15s→30s)."""
        if not _submin_enabled():
            return fallback
        sub = self._resolve_subminute(
            inst,
            int(minute_ts),
            entry=entry,
            entry_ts=entry_ts,
            tp=tp,
            sl=sl,
            t_lo=t_lo,
            t_hi=t_hi,
            side=side,
            trail_floor=trail_floor,
            trail_arm=trail_arm,
            trail_gap=trail_gap,
            peak_ret=peak_ret,
            peak_out=peak_out,
        )
        if sub is not None:
            return sub
        return fallback

    def _ohlc_1m(
        self, inst: str, minute_ts: int, *, fetch: bool = True
    ) -> tuple[float, float, float, float] | None:
        minute_ts = (int(minute_ts) // 60_000) * 60_000
        hour_ts = (minute_ts // bt.HOUR_MS) * bt.HOUR_MS
        for r in self._hour_rows(inst, "1m", hour_ts, fetch=fetch) or []:
            try:
                if int(float(r[0])) != minute_ts:
                    continue
                return float(r[1]), float(r[2]), float(r[3]), float(r[4])
            except Exception:
                continue
        return None

    def adverse_px_at(
        self,
        inst: str,
        t_ms: int,
        side: str,
        *,
        fetch: bool = True,
    ) -> float:
        """Worst 1m extreme of the last fully closed minute at t_ms."""
        t_ms = int(t_ms)
        minute = (t_ms // 60_000) * 60_000
        if t_ms < minute + 60_000 - 1:
            minute -= 60_000
        if minute <= 0:
            return 0.0
        ohlc = self._ohlc_1m(inst, minute, fetch=fetch)
        if ohlc is None:
            return 0.0
        o, h, l, _c = ohlc
        return _bar_adverse_px(str(side or "").lower() == "long", o, h, l)

    def _pessimistic_dual_exit(
        self,
        inst: str,
        minute_ts: int,
        *,
        is_long: bool,
        entry: float,
        sl: float,
        tf: float | None,
    ) -> tuple[float, str] | None:
        ohlc = self._ohlc_1m(inst, int(minute_ts), fetch=not self.offline)
        o = h = l = 0.0
        if ohlc is not None:
            o, h, l, _c = ohlc
        slip = float(self.sl_slip)
        if float(sl or 0) > 0:
            trig = entry * (1.0 - sl) if is_long else entry * (1.0 + sl)
            px = float(trig)
            px = px * (1.0 - slip) if is_long else px * (1.0 + slip)
            return float(px), "sl"
        if tf is not None:
            trig = entry * (1.0 + float(tf)) if is_long else entry * (1.0 - float(tf))
            px = float(trig)
            px = px * (1.0 - slip) if is_long else px * (1.0 + slip)
            return float(px), "trail"
        return None

    def last_px(
        self,
        inst: str,
        t_ms: int,
        maps: dict,
        *,
        fetch: bool = False,
        prefer: tuple[str, ...] = ("1m", "5m", "15m", "30m"),
        allow_maps_fallback: bool = True,
    ) -> float:
        """Causal last at t_ms = close of the last *fully finished* bar before t.

        Never uses the still-forming bar's close (look-ahead).
        allow_maps_fallback=False: never fall back to 1H maps open (基线1m 轨).
        """
        t_ms = int(t_ms)
        hour_ts = (t_ms // bt.HOUR_MS) * bt.HOUR_MS
        bar_ms = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000}
        for bar in prefer:
            ms = bar_ms[bar]
            rows = list(self._hour_rows(inst, bar, hour_ts, fetch=fetch) or [])
            # 整点后未满一根细 K（如 t_hit+30s 补仓）：当前小时尚无已收盘 bar，
            # 必须看上一小时末根，否则 allow_maps_fallback=False 时恒返 0。
            if hour_ts > 0 and (not rows or (t_ms - hour_ts) < ms):
                prev_h = self._hour_rows(
                    inst, bar, hour_ts - bt.HOUR_MS, fetch=fetch
                )
                if prev_h:
                    rows = list(prev_h) + rows
            if not rows:
                continue
            prev = None
            for r in rows:
                try:
                    rt = int(float(r[0]))
                except Exception:
                    continue
                if rt + ms <= t_ms:
                    prev = r
                elif rt >= t_ms:
                    break
            if prev is not None:
                try:
                    c = float(prev[4])
                    if c > 0:
                        return c
                except Exception:
                    pass
        if not allow_maps_fallback:
            return 0.0
        row = (maps.get(inst) or {}).get(hour_ts)
        if row:
            try:
                o = float(row[1])
                if o > 0:
                    return o
            except Exception:
                pass
        return 0.0

    def warm_1m_range(self, insts: list[str], t0: int, t1: int) -> None:
        """Bulk-ensure 1m on disk+mem for insts over [t0,t1). Accuracy-neutral speed.

        Used so last_px_1s / day_open hit RAM instead of per-call HTTP on sparse
        majors (e.g. SOL jan24 almost empty locally).
        """
        t0, t1 = int(t0), int(t1)
        if t1 <= t0:
            return
        expect = max(1, (t1 - t0) // 60_000)
        cover = float(os.environ.get("BT_WARM_1M_COVER") or 0.95)
        for inst in dict.fromkeys(i for i in insts if i):
            rk = (inst, "1m", int(t0), int(t1))
            with self._lock:
                if rk in self._range_done:
                    print(f"  [intrabar] warm done-skip {inst} 1m", flush=True)
                    continue
            stored = self._file_rows(inst, "1m")
            have = 0
            if stored:
                ts_list = self._ts.get((inst, "1m")) or [int(r[0]) for r in stored]
                i0 = bisect.bisect_left(ts_list, t0)
                i1 = bisect.bisect_left(ts_list, t1)
                have = i1 - i0
            if have >= expect * cover:
                with self._lock:
                    self._range_done.add(rk)
                print(
                    f"  [intrabar] warm skip {inst} 1m {have}/{expect}",
                    flush=True,
                )
                continue
            if self.offline:
                print(
                    f"  [intrabar] warm thin {inst} 1m {have}/{expect} (offline)",
                    flush=True,
                )
                continue
            with self._lock:
                self._range_done.add(rk)  # one shot this process
            t_fetch = time.time()
            pages = min(200, max(2, (expect + 299) // 300 + 2))
            try:
                fetched = fetch_history_candles(
                    inst,
                    "1m",
                    after_ms=t0 - 60_000,
                    before_ms=t1,
                    limit=300,
                    pause=self.pause,
                    max_pages=pages,
                    max_retries=3,
                )
            except Exception as e:
                print(f"  [intrabar] warm fail {inst} 1m: {e}", flush=True)
                continue
            if not fetched:
                print(f"  [intrabar] warm empty {inst} 1m", flush=True)
                continue
            fkey = (inst, "1m")
            persist_rows = None
            with self._lock:
                merged = _merge_rows(
                    self._rows_for_disk(self._files.get(fkey) or stored or []),
                    fetched,
                )
                compact = []
                for r in merged:
                    try:
                        compact.append(
                            (
                                int(float(r[0])),
                                float(r[1]),
                                float(r[2]),
                                float(r[3]),
                                float(r[4]),
                            )
                        )
                    except Exception:
                        continue
                keep = int(self.keep_from_ms or 0)
                if keep > 0:
                    compact = [r for r in compact if r[0] >= keep]
                self._files[fkey] = compact
                self._ts[fkey] = [r[0] for r in compact]
                self._loaded.add(fkey)
                self._touch_file(fkey)
                self.n_fetch += 1
                persist_rows = compact
            if persist_rows is not None:
                self._persist_key(fkey, persist_rows)
                with self._lock:
                    self._dirty.discard(fkey)
            ts_list = self._ts.get(fkey) or []
            i0 = bisect.bisect_left(ts_list, t0)
            i1 = bisect.bisect_left(ts_list, t1)
            print(
                f"  [intrabar] warm {inst} 1m {i1 - i0}/{expect} "
                f"fetched={len(fetched)} ({time.time() - t_fetch:.1f}s)",
                flush=True,
            )

    def last_px_1s(self, inst: str, t_ms: int, *, fetch: bool = True) -> float:
        """Causal last *completed* 1s close at/before t_ms. Force HTTP short window.

        Never pulls a full hour of 1s — only a few minutes ending at t_ms.
        Before BT_1S_SINCE (default 2026-05-01) skip 1s (empty/fake). Else fetch
        even if older than 100d. Missing 1s → completed 1m close (not 1H).
        """
        t_ms = int(t_ms)
        ms = 1_000
        # BT_FINE_BAR=1m → skip 1s HTTP entirely (disk 1m bisect). Same causal
        # last-known mark; used when 1s hist is too costly (e.g. full-month aug26).
        force_1m = str(os.environ.get("BT_FINE_BAR") or "").strip().lower() in {
            "1m",
            "m1",
            "minute",
        }
        skip_1s = force_1m or not allow_1s_hist(t_ms)
        # Cache grain: 1s path → per-second; hist 1m proxy → per-minute bucket.
        grain = 60_000 if skip_1s else 1_000
        bucket = (t_ms // grain) * grain
        ck = (inst, grain, bucket, bool(fetch))
        with self._lock:
            hit = self._last_px_cache.get(ck)
        if hit is not None and hit > 0:
            return hit

        def _remember(px: float) -> float:
            if px > 0:
                with self._lock:
                    self._last_px_cache[ck] = float(px)
                    # soft cap
                    if len(self._last_px_cache) > 50_000:
                        # drop oldest ~half (dict insertion order)
                        for _ in range(len(self._last_px_cache) // 2):
                            self._last_px_cache.pop(next(iter(self._last_px_cache)), None)
            return px

        if not skip_1s:
            # Prefer hour-bucket 1s (one HTTP / hour / inst), then bisect — not a
            # new short-window fetch every 30s poll (that crawls OKX under NO_PERSIST).
            def _last_1s_close(*, do_fetch: bool) -> float:
                h0 = (t_ms // bt.HOUR_MS) * bt.HOUR_MS
                rows = self._hour_rows(inst, "1s", h0, fetch=bool(do_fetch)) or []
                if t_ms - h0 < 2_000 and h0 > 0:
                    prev_h = self._hour_rows(
                        inst, "1s", h0 - bt.HOUR_MS, fetch=bool(do_fetch)
                    )
                    if prev_h:
                        rows = list(prev_h) + list(rows)
                if not rows:
                    return 0.0
                prev = None
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                    except Exception:
                        continue
                    if rt + ms <= t_ms:
                        prev = r
                    elif rt >= t_ms:
                        break
                if prev is None:
                    return 0.0
                try:
                    c = float(prev[4])
                    return c if c > 0 else 0.0
                except Exception:
                    return 0.0

            for do_fetch in ((False, True) if fetch else (False,)):
                px = _last_1s_close(do_fetch=bool(do_fetch))
                if px > 0:
                    return _remember(px)
            # Fallback: short window (edge / sparse hour)
            for lookback in (180_000, 600_000):
                t0 = t_ms - lookback
                rows = self._window_rows(inst, "1s", t0, t_ms, fetch=bool(fetch))
                if not rows:
                    continue
                prev = None
                for r in rows:
                    try:
                        rt = int(float(r[0]))
                    except Exception:
                        continue
                    if rt + ms <= t_ms:
                        prev = r
                    elif rt >= t_ms:
                        break
                if prev is not None:
                    try:
                        c = float(prev[4])
                        if c > 0:
                            return _remember(c)
                    except Exception:
                        pass
        # Hist miss / skip: completed 1m close via bisect on loaded series
        # (avoid per-poll _window_rows on 600k-row files — same causal px).
        def _last_1m_close(*, do_fetch: bool) -> float:
            series = self._file_rows(inst, "1m")
            ts_list = self._ts.get((inst, "1m")) or []
            if not series or not ts_list:
                if do_fetch and not self.offline:
                    # one hour bucket around t_ms
                    h0 = (t_ms // bt.HOUR_MS) * bt.HOUR_MS
                    self._hour_rows(inst, "1m", h0, fetch=True)
                    if t_ms - h0 < 60_000 and h0 > 0:
                        self._hour_rows(inst, "1m", h0 - bt.HOUR_MS, fetch=True)
                    series = self._file_rows(inst, "1m")
                    ts_list = self._ts.get((inst, "1m")) or []
            if not series or not ts_list:
                return 0.0
            # last bar with open_ts + 60s <= t_ms
            i = bisect.bisect_right(ts_list, t_ms - 60_000) - 1
            if i < 0:
                if do_fetch and not self.offline:
                    h0 = (t_ms // bt.HOUR_MS) * bt.HOUR_MS
                    self._hour_rows(inst, "1m", h0, fetch=True)
                    if h0 > 0:
                        self._hour_rows(inst, "1m", h0 - bt.HOUR_MS, fetch=True)
                    series = self._file_rows(inst, "1m")
                    ts_list = self._ts.get((inst, "1m")) or []
                    i = bisect.bisect_right(ts_list, t_ms - 60_000) - 1
                if i < 0:
                    return 0.0
            try:
                c = float(series[i][4])
                return c if c > 0 else 0.0
            except Exception:
                return 0.0

        for do_fetch in ((False, True) if fetch else (False,)):
            px = _last_1m_close(do_fetch=bool(do_fetch))
            if px > 0:
                return _remember(px)
        return 0.0

    def first_touch(
        self,
        inst: str,
        hour_ts: int,
        *,
        entry: float,
        entry_ts: int,
        tp: float,
        sl: float,
        hour_row: list | None = None,
        side: str = "short",
        trail_floor: float | None = None,
        trail_arm: float = 0.0,
        trail_gap: float = 0.0,
        peak_ret: float = 0.0,
        peak_out: list[float] | None = None,
    ) -> tuple[int, float, str, str] | None:
        """TP/SL/trail after entry_ts inside this hour. None = no touch.

        Holding default (BT_HOLD_GATE=1m): walk closed 1m every hour.
        Opt-in (BT_HOLD_GATE=1h): 1H OHLC gate; touch → 60×1m timing.
        Mid-hour entry hour always walks 1m. 1m touch (single or dual) → sub-minute.
        """
        is_long = str(side or "short").lower() == "long"
        t_end = int(hour_ts) + bt.HOUR_MS
        if int(entry_ts) >= t_end:
            return None
        tf = float(trail_floor) if trail_floor is not None else None
        if tf is not None and tf < 0:
            tf = None
        arm = max(0.0, float(trail_arm or 0.0))
        gap = max(0.0, float(trail_gap or 0.0))
        peak0 = max(0.0, float(peak_ret or 0.0))
        peak_box = peak_out if peak_out is not None else [peak0]
        peak_box[0] = peak0
        trail_dyn = {
            "trail_arm": arm,
            "trail_gap": gap,
            "peak_ret": peak0,
            "peak_out": peak_box,
        }
        known_at_open = int(entry_ts) <= int(hour_ts) and hour_row is not None
        hold_gate_1h = _hold_gate_1h()
        need_1m = False
        if known_at_open and hold_gate_1h:
            miss = [0]
            # Legacy: peek 1H only as a gate; never stamp exits on 1H.
            hit_1h = _first_clear_touch(
                [hour_row],
                entry=entry,
                entry_ts=entry_ts,
                tp=tp,
                sl=sl,
                on_dual="ambiguous",
                bar_ms=int(bt.HOUR_MS),
                miss_tp=miss,
                side=side,
                trail_floor=tf,
                **trail_dyn,
                **self._touch_kw(),
            )
            self.n_tp_miss += miss[0]
            if hit_1h is None:
                # 1H gate miss: do not leak hour-extreme peak into peak_out —
                # next next_hit would arm trail at entry off that peak (phantom).
                peak_box[0] = peak0
                # No TP/SL/trail this hour (peak may still have ratcheted on 1H).
                return None
            need_1m = True
        else:
            # BT_HOLD_GATE=1m, or mid-hour entry (1H includes pre-entry path).
            need_1m = True

        if not need_1m:
            return None

        self.n_resolve += 1
        if (
            str(self.last_bar) == "1s"
            and allow_1s_hist(int(hour_ts))
            and self._1s_fail_n.get(inst, 0) < 3
        ):
            t0 = max(int(hour_ts), int(entry_ts))
            got_any = False
            empty_n = 0
            while t0 < t_end and self._1s_fail_n.get(inst, 0) < 3:
                t1 = min(t0 + 300_000, t_end)
                srows = self._window_rows(inst, "1s", t0, t1, fetch=True)
                if not srows:
                    empty_n += 1
                    if empty_n >= 2:
                        self._1s_fail_n[inst] = self._1s_fail_n.get(inst, 0) + 1
                        break
                    t0 = t1
                    continue
                empty_n = 0
                got_any = True
                miss = [0]
                hit = _first_clear_touch(
                    srows,
                    entry=entry,
                    entry_ts=entry_ts,
                    tp=tp,
                    sl=sl,
                    on_dual="skip",
                    bar_ms=1_000,
                    miss_tp=miss,
                    side=side,
                    trail_floor=tf,
                    **trail_dyn,
                    **self._touch_kw(),
                )
                self.n_tp_miss += miss[0]
                if hit is not None and _is_amb(hit) is None:
                    t, ret, reason = hit
                    if int(hour_ts) <= int(t) < t_end:
                        self.n_1s_hit += 1
                        self.n_by_bar["1s"] = self.n_by_bar.get("1s", 0) + 1
                        return int(t), float(ret), str(reason), "1s"
                t0 = t1
            if got_any:
                self.n_1s_hit += 1
                return None
            self.n_1s_miss += 1

        # 1H dual (or mid-hour): walk 60×1m (or full cascade if opted in).
        cascade = _cascade_bars()
        if not cascade:
            self.n_fallback += 1
            return None
        last: tuple[int, float, str, str] | None = None
        saw_1m = False
        for bar in cascade:
            rows = self._hour_rows(inst, bar, hour_ts, fetch=not self.offline)
            if bar == "1m" and rows:
                saw_1m = True
            if not rows:
                continue
            miss = [0]
            trail_dyn["peak_ret"] = peak0
            peak_box[0] = peak0
            hit = _first_clear_touch(
                rows,
                entry=entry,
                entry_ts=entry_ts,
                tp=tp,
                sl=sl,
                on_dual="ambiguous" if bar == "1m" else "skip",
                bar_ms=BAR_MS[bar],
                miss_tp=miss,
                side=side,
                trail_floor=tf,
                **trail_dyn,
                **self._touch_kw(),
            )
            self.n_tp_miss += miss[0]
            amb = _is_amb(hit) if hit is not None else None
            if amb is not None and bar == "1m":
                if _submin_enabled():
                    sub = self._resolve_subminute(
                        inst,
                        amb,
                        entry=entry,
                        entry_ts=entry_ts,
                        tp=tp,
                        sl=sl,
                        t_lo=int(hour_ts),
                        t_hi=t_end,
                        side=side,
                        trail_floor=tf,
                        trail_arm=arm,
                        trail_gap=gap,
                        peak_ret=peak0,
                        peak_out=peak_box,
                    )
                    if sub is not None:
                        return sub
                dual = self._pessimistic_dual_exit(
                    inst,
                    int(amb),
                    is_long=is_long,
                    entry=entry,
                    sl=sl,
                    tf=tf,
                )
                if dual is not None:
                    fill_px, kind = dual
                    self.n_fallback += 1
                    if kind == "sl":
                        self.n_dual_sl += 1
                    tag = "1m_dual_sl" if kind == "sl" else "1m_dual_trail"
                    return int(amb), _px_ret(entry, fill_px, side=side), kind, tag
                self.n_fallback += 1
                self.n_dual_sl += 1
                return int(amb), _px_ret(entry, entry, side=side), "sl", "1m_dual_sl"
            if amb is not None:
                continue
            if hit is None:
                continue
            t, ret, reason = hit
            if not (int(hour_ts) <= int(t) < t_end):
                continue
            last = (int(t), float(ret), str(reason), bar)
        if last is not None:
            bar = last[3]
            if bar == "1m":
                last = self._refine_1m_to_submin(
                    inst,
                    last[0],
                    entry=entry,
                    entry_ts=entry_ts,
                    tp=tp,
                    sl=sl,
                    t_lo=int(hour_ts),
                    t_hi=t_end,
                    side=side,
                    trail_floor=tf,
                    trail_arm=arm,
                    trail_gap=gap,
                    peak_ret=float(peak_box[0]),
                    peak_out=peak_box,
                    fallback=last,
                )
            bar = last[3]
            self.n_by_bar[bar] = self.n_by_bar.get(bar, 0) + 1
            return last
        if not saw_1m:
            rows_1m = self._hour_rows(inst, "1m", hour_ts, fetch=not self.offline)
            if rows_1m:
                miss = [0]
                trail_dyn["peak_ret"] = peak0
                peak_box[0] = peak0
                hit = _first_clear_touch(
                    rows_1m,
                    entry=entry,
                    entry_ts=entry_ts,
                    tp=tp,
                    sl=sl,
                    on_dual="ambiguous",
                    bar_ms=BAR_MS["1m"],
                    miss_tp=miss,
                    side=side,
                    trail_floor=tf,
                    **trail_dyn,
                    **self._touch_kw(),
                )
                self.n_tp_miss += miss[0]
                amb = _is_amb(hit) if hit is not None else None
                if amb is not None:
                    if _submin_enabled():
                        sub = self._resolve_subminute(
                            inst,
                            amb,
                            entry=entry,
                            entry_ts=entry_ts,
                            tp=tp,
                            sl=sl,
                            t_lo=int(hour_ts),
                            t_hi=t_end,
                            side=side,
                            trail_floor=tf,
                            trail_arm=arm,
                            trail_gap=gap,
                            peak_ret=peak0,
                            peak_out=peak_box,
                        )
                        if sub is not None:
                            return sub
                elif hit is not None:
                    t, ret, reason = hit
                    if int(hour_ts) <= int(t) < t_end:
                        timed = self._refine_1m_to_submin(
                            inst,
                            int(t),
                            entry=entry,
                            entry_ts=entry_ts,
                            tp=tp,
                            sl=sl,
                            t_lo=int(hour_ts),
                            t_hi=t_end,
                            side=side,
                            trail_floor=tf,
                            trail_arm=arm,
                            trail_gap=gap,
                            peak_ret=float(peak_box[0]),
                            peak_out=peak_box,
                            fallback=(int(t), float(ret), str(reason), "1m"),
                        )
                        self.n_by_bar[timed[3]] = self.n_by_bar.get(timed[3], 0) + 1
                        return timed
            self.n_fallback += 1
            if self.offline:
                raise RuntimeError(
                    f"IntraBarResolver offline=True cannot resolve 1H-dual without 1m "
                    f"{inst} hour={hour_ts}; must use offline=False (HTTP pull). "
                    f"Probes are not exempt (bt-intrabar-resolve)."
                )
            raise RuntimeError(
                f"IntraBar 1H-dual requires 1m after HTTP pull "
                f"{inst} hour={hour_ts}; refuse 1H_fallback guess"
            )
        return None

    def resolve(
        self,
        inst: str,
        hour_ts: int,
        *,
        entry: float,
        entry_ts: int,
        tp: float,
        sl: float,
        side: str = "short",
    ) -> tuple[int, float, str, str]:
        hit = self.first_touch(
            inst,
            hour_ts,
            entry=entry,
            entry_ts=entry_ts,
            tp=tp,
            sl=sl,
            side=side,
        )
        if hit is not None:
            return hit
        self.n_fallback += 1
        # Hard ban: no 1H_fallback — must have pulled 1m (bt-intrabar-resolve).
        if self.offline:
            raise RuntimeError(
                f"IntraBarResolver offline=True cannot 1H_fallback dual-touch "
                f"{inst} hour={hour_ts}; must use offline=False (HTTP pull). "
                f"Probes are not exempt (bt-intrabar-resolve)."
            )
        raise RuntimeError(
            f"IntraBar resolve: no fine-bar hit after pull {inst} hour={hour_ts}; "
            f"refuse 1H_fallback_sl"
        )
