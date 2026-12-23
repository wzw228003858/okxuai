"""Candle helpers: 4H aggregate, time indexing, BJ clock."""
from __future__ import annotations

import bisect
from datetime import datetime, timedelta, timezone
from typing import Optional

BJ = timezone(timedelta(hours=8))


def ms_to_bj(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(BJ)


def bj_hhmm_on_day(day: datetime, hh: int, mm: int) -> int:
    """UTC ms for BJ date(day) at hh:mm."""
    d = day.astimezone(BJ) if day.tzinfo else day.replace(tzinfo=BJ)
    local = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return int(local.astimezone(timezone.utc).timestamp() * 1000)


def iter_place_times(start_ms: int, end_ms: int, *, hh: int = 8, mm: int = 20) -> list[int]:
    out: list[int] = []
    t = ms_to_bj(start_ms)
    day = t.replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = ms_to_bj(end_ms)
    while day <= end_dt:
        ts = bj_hhmm_on_day(day, hh, mm)
        if start_ms <= ts < end_ms:
            out.append(ts)
        day += timedelta(days=1)
    return out


def aggregate_4h_from_1h(rows_1h: list[list[str]]) -> list[list[str]]:
    """OKX 4H buckets aligned to UTC 00/04/08/12/16/20."""
    buckets: dict[int, list[list[str]]] = {}
    for r in rows_1h:
        try:
            t = int(float(r[0]))
        except Exception:
            continue
        b = t - (t % 14_400_000)
        buckets.setdefault(b, []).append(r)
    out: list[list[str]] = []
    for b in sorted(buckets):
        chunk = buckets[b]
        if len(chunk) < 1:
            continue
        o = float(chunk[0][1])
        h = max(float(x[2]) for x in chunk)
        l = min(float(x[3]) for x in chunk)
        c = float(chunk[-1][4])
        vol = 0.0
        for x in chunk:
            if len(x) > 5:
                try:
                    vol += float(x[5])
                except Exception:
                    pass
        out.append([str(b), str(o), str(h), str(l), str(c), str(vol)])
    return out


def end_i_at_or_before(rows: list[list[str]], ts_ms: int) -> int:
    """Exclusive end index: last bar with open_ts < ts_ms (may still be forming)."""
    if not rows:
        return 0
    keys = [int(float(r[0])) for r in rows]
    return bisect.bisect_left(keys, ts_ms)


def end_i_closed_before(rows: list[list[str]], ts_ms: int, bar_ms: int) -> int:
    """Exclusive end: only bars whose close time (open+bar_ms) is ≤ ts_ms.

    At BJ 08:20 (= UTC 00:20) this drops the in-progress UTC 00:00 1H/4H bar.
    """
    if not rows or bar_ms <= 0:
        return 0
    # close_ts = open + bar_ms ≤ ts  ⇒  open ≤ ts - bar_ms
    cutoff = int(ts_ms) - int(bar_ms)
    keys = [int(float(r[0])) for r in rows]
    return bisect.bisect_right(keys, cutoff)


def last_close_closed_before(
    rows: list[list[str]], ts_ms: int, bar_ms: int
) -> Optional[float]:
    i = end_i_closed_before(rows, ts_ms, bar_ms)
    if i <= 0:
        return None
    return float(rows[i - 1][4])


def close_24h_ago(rows_1h: list[list[str]], ts_ms: int) -> Optional[float]:
    """Close of the 1H bar that was fully closed ~24h before ts."""
    target = int(ts_ms) - 86_400_000
    return last_close_closed_before(rows_1h, target, 3_600_000)


def slice_candles_window(
    rows: list[list[str]],
    start_ms: int,
    end_ms: int,
    *,
    pad_before_ms: int = 3 * 86_400_000,
    pad_after_ms: int = 86_400_000,
) -> list[list[str]]:
    """Keep bars with open_ts in [start-pad_before, end+pad_after).

    Used to avoid loading multi-year 1m into memory for short BT windows.
    """
    if not rows:
        return []
    t0 = int(start_ms) - int(pad_before_ms)
    t1 = int(end_ms) + int(pad_after_ms)
    if t1 <= t0:
        return []
    keys = [int(float(r[0])) for r in rows]
    i0 = bisect.bisect_left(keys, t0)
    i1 = bisect.bisect_left(keys, t1)
    return rows[i0:i1]


def price_at_decision(
    rows_1m: list[list[str]],
    rows_1h: list[list[str]],
    ts_ms: int,
    *,
    rows_4h: list[list[str]] | None = None,
    max_1m_staleness_ms: int = 5 * 60_000,
) -> tuple[float, str]:
    """Causal px at decision: latest fully closed 1m if fresh, else fully closed 1H.

    rows_4h kept for API compat; not used in this (legacy) path.
    """
    del rows_4h  # unused — legacy prefer 1m/1H
    if rows_1m:
        i = end_i_closed_before(rows_1m, ts_ms, 60_000)
        if i > 0:
            open_ts = int(float(rows_1m[i - 1][0]))
            close_ts = open_ts + 60_000
            # Reject gap-stale 1m (e.g. store jumps weeks).
            if close_ts >= int(ts_ms) - int(max_1m_staleness_ms):
                return float(rows_1m[i - 1][4]), "1m_close"
    px = last_close_closed_before(rows_1h, ts_ms, 3_600_000)
    if px is not None:
        return px, "1h_close"
    return 0.0, "missing"
