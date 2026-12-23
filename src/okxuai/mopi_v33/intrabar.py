"""Absolute-price intrabar touch resolution for mopi v3.3.

Coarse path defaults to 1H; entry / TP / SL drill 30m→15m→5m→1m
(only the touched window).
"""
from __future__ import annotations

import bisect
from typing import Literal, Optional

from okxuai.history import fetch_history_candles, load_stored_candles

CASCADE = ("30m", "15m", "5m", "1m")
DRILL_AFTER_1H = CASCADE
# When 1m is preloaded for the BT window, skip mid TFs (same/finer result, much faster).
DRILL_1H_TO_1M = ("1m",)
BAR_MS = {
    "30m": 1_800_000,
    "15m": 900_000,
    "5m": 300_000,
    "1m": 60_000,
    "1H": 3_600_000,
}

Side = Literal["short", "long"]
HitKind = Literal["sl", "tp"]


# id(rows) -> (len, keys). list cannot hold attrs; WeakKeyDict also fails on list.
_TS_KEY_CACHE: dict[int, tuple[int, list[int]]] = {}


def _row_ts_keys(rows: list[list[str]]) -> list[int]:
    rid = id(rows)
    n = len(rows)
    hit = _TS_KEY_CACHE.get(rid)
    if hit is not None and hit[0] == n:
        return hit[1]
    keys = [int(float(r[0])) for r in rows]
    _TS_KEY_CACHE[rid] = (n, keys)
    # Bound cache size (full-series ids are stable for the BT process).
    if len(_TS_KEY_CACHE) > 64:
        for k in list(_TS_KEY_CACHE.keys())[:32]:
            _TS_KEY_CACHE.pop(k, None)
    return keys


def _slice(rows: list[list[str]], t0: int, t1: int) -> list[list[str]]:
    if not rows:
        return []
    # Rebuilding 500k+ keys per call was the BT hotspot; cache by id(rows).
    keys = _row_ts_keys(rows)
    i0 = bisect.bisect_left(keys, t0)
    i1 = bisect.bisect_left(keys, t1)
    return rows[i0:i1]


def _ohlc(r: list[str]) -> tuple[int, float, float, float, float]:
    t = int(float(r[0]))
    o = float(r[1])
    h = float(r[2])
    l = float(r[3])
    c = float(r[4]) if len(r) > 4 else o
    return t, o, h, l, c


def first_limit_touch(
    rows: list[list[str]],
    *,
    side: Side,
    limit: float,
    after_ts: int,
) -> Optional[tuple[int, float]]:
    """First bar after after_ts that touches limit. Fill at limit (maker)."""
    for r in rows:
        t, o, h, l, _c = _ohlc(r)
        if t < after_ts:
            continue
        if side == "short":
            if o >= limit or h >= limit:
                return t, float(limit)
        else:
            if o <= limit or l <= limit:
                return t, float(limit)
    return None


def _hits_on_bar(
    *,
    side: Side,
    o: float,
    h: float,
    l: float,
    sl: float,
    tp: Optional[float],
) -> tuple[bool, bool]:
    if side == "long":
        hit_sl = o <= sl or l <= sl
        hit_tp = tp is not None and (o >= tp or h >= tp)
    else:
        hit_sl = o >= sl or h >= sl
        hit_tp = tp is not None and (o <= tp or l <= tp)
    return hit_sl, hit_tp


def _open_priority(
    *,
    side: Side,
    o: float,
    sl: float,
    tp: Optional[float],
) -> Optional[HitKind]:
    """If open already through a level, that fills at open first."""
    if side == "long":
        if o <= sl:
            return "sl"
        if tp is not None and o >= tp:
            return "tp"
    else:
        if o >= sl:
            return "sl"
        if tp is not None and o <= tp:
            return "tp"
    return None


def walk_levels_on_rows(
    rows: list[list[str]],
    *,
    side: Side,
    entry_ts: int,
    sl: float,
    tp: Optional[float],
    on_dual: str = "ambiguous",
    bar_ms: int = 60_000,
) -> tuple[int, float, HitKind] | tuple[str, int] | None:
    """
    Walk bars after entry. Returns (ts, fill_px, kind) or ('ambiguous', ts) or None.
    Conservative: SL before TP on unresolved dual when on_dual='sl'.
    """
    del bar_ms
    for r in rows:
        t, o, h, l, _c = _ohlc(r)
        if t < entry_ts:
            continue
        op = _open_priority(side=side, o=o, sl=sl, tp=tp)
        if op == "sl":
            return (
                t,
                o if (side == "long" and o <= sl) or (side == "short" and o >= sl) else sl,
                "sl",
            )
        if op == "tp" and tp is not None:
            return (
                t,
                o if (side == "long" and o >= tp) or (side == "short" and o <= tp) else tp,
                "tp",
            )

        hit_sl, hit_tp = _hits_on_bar(side=side, o=o, h=h, l=l, sl=sl, tp=tp)
        if hit_sl and hit_tp:
            if on_dual == "skip":
                continue
            if on_dual == "sl":
                return t, sl, "sl"
            return ("ambiguous", t)
        if hit_sl:
            return t, sl, "sl"
        if hit_tp and tp is not None:
            return t, tp, "tp"
    return None


def _drill_bars_after(
    prefer_coarse: str, *, after_1h: tuple[str, ...] | None = None
) -> tuple[str, ...]:
    if prefer_coarse == "1H":
        return after_1h if after_1h is not None else DRILL_AFTER_1H
    if prefer_coarse in CASCADE:
        i = CASCADE.index(prefer_coarse)
        return CASCADE[i + 1 :]
    return ()


class AbsIntraResolver:
    """Disk-first candle cache; mid TFs fetched only when missing and online."""

    def __init__(
        self,
        *,
        preload: dict[tuple[str, str], list[list[str]]] | None = None,
        offline: bool = True,
        allow_1s_fetch: bool = False,
        forbid_disk_bars: frozenset[str] | None = None,
        drill_after_1h: tuple[str, ...] | None = None,
    ) -> None:
        self._files: dict[tuple[str, str], list[list[str]]] = dict(preload or {})
        self._win: dict[tuple[str, str, int, int], list[list[str]]] = {}
        self.offline = bool(offline)
        self.allow_1s_fetch = False  # kept for API compat; unused (drill stops at 1m)
        self.forbid_disk_bars = frozenset(forbid_disk_bars or ())
        self.drill_after_1h = (
            tuple(drill_after_1h) if drill_after_1h is not None else DRILL_AFTER_1H
        )
        self.n_fallback = 0
        self.n_by_bar: dict[str, int] = {}
        self.approx_notes: list[str] = []

    def rows(self, inst: str, bar: str) -> list[list[str]]:
        key = (inst, bar)
        if key not in self._files:
            if bar in self.forbid_disk_bars:
                # Must be preloaded windowed (e.g. 1m) — never pull multi-year disk.
                self._files[key] = []
            else:
                self._files[key] = load_stored_candles(inst, bar) or []
        return self._files[key]

    def rows_window(
        self,
        inst: str,
        bar: str,
        t0: int,
        t1: int,
        *,
        fetch: bool = True,
    ) -> list[list[str]]:
        """Bars in [t0, t1). Optional HTTP only when not offline."""
        t0, t1 = int(t0), int(t1)
        if t1 <= t0:
            return []
        wkey = (inst, bar, t0, t1)
        if wkey in self._win:
            return self._win[wkey]
        stored = _slice(self.rows(inst, bar), t0, t1)
        if stored:
            self._win[wkey] = stored
            return stored
        if not fetch or self.offline:
            self._win[wkey] = stored
            return stored
        try:
            fetched = fetch_history_candles(
                inst,
                bar,
                after_ms=t0,
                before_ms=t1,
                limit=120,
                pause=0.05,
                max_pages=4,
                max_retries=3,
            )
            rows = [r for r in (fetched or []) if t0 <= int(float(r[0])) < t1]
            if rows:
                merged = self.rows(inst, bar)
                by = {int(float(r[0])): r for r in merged}
                for r in rows:
                    by[int(float(r[0]))] = r
                self._files[(inst, bar)] = [by[k] for k in sorted(by)]
                stored = _slice(self._files[(inst, bar)], t0, t1)
        except Exception as e:
            note = f"fetch_fail {inst} {bar}: {e}"
            if note not in self.approx_notes and len(self.approx_notes) < 30:
                self.approx_notes.append(note)
        self._win[wkey] = stored
        return stored

    def resolve_limit_fill(
        self,
        inst: str,
        *,
        side: Side,
        limit: float,
        after_ts: int,
        until_ts: int,
        prefer_coarse: str = "1H",
    ) -> Optional[tuple[int, float, str]]:
        """First limit touch: 1H scan then drill to 1m inside that hour."""
        coarse = self.rows(inst, prefer_coarse)
        hit = first_limit_touch(
            _slice(coarse, after_ts, until_ts),
            side=side,
            limit=limit,
            after_ts=after_ts,
        )
        if hit is None:
            return None
        t0, px = hit
        pref_ms = BAR_MS.get(prefer_coarse, 3_600_000)
        win0 = int(t0)
        win1 = min(int(until_ts), win0 + pref_ms)
        last_ts, last_px, last_bar = int(t0), float(px), prefer_coarse

        for bar in _drill_bars_after(prefer_coarse, after_1h=self.drill_after_1h):
            rows = self.rows_window(inst, bar, win0, win1, fetch=(bar == "1m"))
            hit2 = first_limit_touch(
                rows, side=side, limit=limit, after_ts=max(after_ts, win0)
            )
            if hit2 is None:
                continue
            last_ts, last_px = int(hit2[0]), float(hit2[1])
            last_bar = bar
            bms = BAR_MS[bar]
            win0 = last_ts
            win1 = min(win1, last_ts + bms)
            if bar == "1m":
                break

        self.n_by_bar[last_bar] = self.n_by_bar.get(last_bar, 0) + 1
        return last_ts, last_px, last_bar

    def resolve_exit(
        self,
        inst: str,
        *,
        side: Side,
        entry_ts: int,
        until_ts: int,
        sl: float,
        tp: Optional[float],
        prefer_coarse: str = "1H",
        dual_sl_first: bool = False,
        drill_to_1s: bool = False,
        drill_to_1m: bool = True,
    ) -> Optional[tuple[int, float, HitKind, str]]:
        """
        Resolve first exit among SL / TP until until_ts.

        Default: scan on 1H, then drill to 1m for fill time / dual resolve.
        1m dual-touch → SL first (no 30s/1s).
        """
        del drill_to_1s  # API compat; finest bar is 1m
        coarse = self.rows(inst, prefer_coarse)
        chunk = _slice(coarse, entry_ts, until_ts)
        on_dual = "sl" if dual_sl_first else "ambiguous"
        hit = walk_levels_on_rows(
            chunk,
            side=side,
            entry_ts=entry_ts,
            sl=sl,
            tp=tp,
            on_dual=on_dual,
            bar_ms=BAR_MS.get(prefer_coarse, 60_000),
        )
        if hit is None:
            return None

        clear: Optional[tuple[int, float, HitKind]] = None
        if isinstance(hit, tuple) and hit[0] != "ambiguous":
            clear = hit  # type: ignore[assignment]
            amb_t = int(clear[0])
            if dual_sl_first or not drill_to_1m:
                self.n_by_bar[prefer_coarse] = self.n_by_bar.get(prefer_coarse, 0) + 1
                t, px, kind = clear
                return int(t), float(px), kind, prefer_coarse
        else:
            amb_t = int(hit[1])  # type: ignore[index]

        pref_ms = BAR_MS.get(prefer_coarse, 3_600_000)
        win0 = max(int(entry_ts), int(amb_t))
        win1 = min(int(until_ts), int(amb_t) + pref_ms)
        last_clear = clear
        last_bar = prefer_coarse

        for bar in _drill_bars_after(prefer_coarse, after_1h=self.drill_after_1h):
            bms = BAR_MS[bar]
            # At 1m: dual → SL (finest resolution we use).
            on_d = "sl" if bar == "1m" else "ambiguous"
            rows = self.rows_window(inst, bar, win0, win1, fetch=(bar == "1m"))
            hit2 = walk_levels_on_rows(
                rows,
                side=side,
                entry_ts=entry_ts,
                sl=sl,
                tp=tp,
                on_dual=on_d,
                bar_ms=bms,
            )
            if hit2 is None:
                continue
            if isinstance(hit2, tuple) and hit2[0] == "ambiguous":
                win0 = max(win0, int(hit2[1]))  # type: ignore[index]
                win1 = min(win1, win0 + bms)
                continue
            t, px, kind = hit2  # type: ignore[misc]
            last_clear = (int(t), float(px), kind)  # type: ignore[assignment]
            last_bar = bar
            if bar == "1m":
                break
            win0 = int(t)
            win1 = min(win1, int(t) + bms)

        if last_clear is not None:
            self.n_by_bar[last_bar] = self.n_by_bar.get(last_bar, 0) + 1
            t, px, kind = last_clear
            return int(t), float(px), kind, last_bar

        self.n_fallback += 1
        note = f"fine_missing→SL_before_TP inst={inst} t={amb_t} bar={prefer_coarse}"
        if note not in self.approx_notes:
            self.approx_notes.append(note)
        hit3 = walk_levels_on_rows(
            _slice(coarse, entry_ts, until_ts),
            side=side,
            entry_ts=entry_ts,
            sl=sl,
            tp=tp,
            on_dual="sl",
            bar_ms=pref_ms,
        )
        if hit3 is None or (isinstance(hit3, tuple) and hit3[0] == "ambiguous"):
            return amb_t, sl, "sl", "fallback_sl"
        t, px, kind = hit3  # type: ignore[misc]
        return int(t), float(px), kind, "fallback_sl"  # type: ignore[return-value]
