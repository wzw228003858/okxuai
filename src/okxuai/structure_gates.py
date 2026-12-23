"""Market gates for structure trading: session, DXY proxy, news halt, psych levels."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .paths import app_root

# UTC session windows (gold liquidity)
ASIA = (0, 6)  # [start, end) hour UTC
LONDON = (7, 12)
NY_OVERLAP = (13, 16)


@dataclass
class GateContext:
    session: str = "other"  # asia|london|overlap|other
    dxy_bias: str = "neutral"  # long_gold|short_gold|neutral  (long_gold = USD weak)
    dxy_slope: float = 0.0
    news_halt: bool = False
    news_reason: str = ""
    break_confirm_extra: int = 0  # add to pending bars required
    allow_aggressive_break: bool = False  # overlap: confirm faster
    updated_at: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "dxy_bias": self.dxy_bias,
            "dxy_slope": round(self.dxy_slope, 6),
            "news_halt": self.news_halt,
            "news_reason": self.news_reason,
            "break_confirm_extra": self.break_confirm_extra,
            "allow_aggressive_break": self.allow_aggressive_break,
            "updated_at": self.updated_at,
            "detail": self.detail,
        }


def utc_hour(ts: Optional[float] = None) -> int:
    dt = datetime.fromtimestamp(ts or time.time(), tz=timezone.utc)
    return dt.hour


def classify_session(ts: Optional[float] = None) -> str:
    h = utc_hour(ts)
    if ASIA[0] <= h < ASIA[1]:
        return "asia"
    if LONDON[0] <= h < LONDON[1]:
        return "london"
    if NY_OVERLAP[0] <= h < NY_OVERLAP[1]:
        return "overlap"
    return "other"


def session_break_rules(session: str) -> tuple[int, bool]:
    """Return (extra_confirm_bars, allow_aggressive)."""
    if session == "asia":
        return 1, False  # stricter: need +1 bar
    if session == "overlap":
        return 0, True  # can confirm on schedule
    if session == "london":
        return 0, False
    return 1, False


def _ema(closes: list[float], n: int) -> Optional[float]:
    if len(closes) < n:
        return None
    k = 2 / (n + 1)
    e = closes[0]
    for c in closes[1:]:
        e = c * k + e * (1 - k)
    return e


def dxy_bias_from_eur_candles(candles: list[list[str]], *, ema_n: int = 10) -> tuple[str, float]:
    """
    Proxy USD via synthetic EURUSD (BTC-USDT/BTC-EUR): EUR↑ ⇒ USD弱 ⇒ favor gold longs.
    Returns (bias, slope_rel).
    """
    if len(candles) < ema_n + 3:
        return "neutral", 0.0
    closes = [float(c[4]) for c in candles]
    e1 = _ema(closes[:-3], ema_n)
    e2 = _ema(closes, ema_n)
    if e1 is None or e2 is None or e1 <= 0:
        return "neutral", 0.0
    slope = (e2 - e1) / e1
    # threshold ~0.15% over short window
    if slope > 0.0015:
        return "long_gold", slope  # EUR up → USD weak
    if slope < -0.0015:
        return "short_gold", slope
    return "neutral", slope


def fetch_eur_candles(client: Any, *, bar: str = "1D", limit: int = 30) -> list[list[str]]:
    """
    Synthetic EURUSD proxy via BTC-USDT / BTC-EUR (OKX has no EUR-USDT spot).
    Returns candle rows oldest→newest with close = USDT_per_EUR ≈ EURUSD.
    """
    try:
        u = client.get_candles("BTC-USDT", bar=bar, limit=limit)
        e = client.get_candles("BTC-EUR", bar=bar, limit=limit)
        u_rows = list(reversed(u.get("data") or []))
        e_rows = list(reversed(e.get("data") or []))
        by_e = {int(r[0]): r for r in e_rows}
        out: list[list[str]] = []
        for ur in u_rows:
            ts = int(ur[0])
            er = by_e.get(ts)
            if not er:
                continue
            try:
                bu = float(ur[4])
                be = float(er[4])
                if be <= 0 or bu <= 0:
                    continue
                fx = bu / be  # USDT per EUR
                # reuse OKX candle shape: ts,o,h,l,c,vol...
                out.append([str(ts), str(fx), str(fx), str(fx), str(fx), "0"])
            except Exception:
                continue
        return out
    except Exception:
        return []


def fetch_eur_candles_public(*, bar: str = "1D", limit: int = 100) -> list[list[str]]:
    """Public HTTP fallback (no client) for backtests."""
    try:
        import requests

        session = requests.Session()
        session.trust_env = False

        def _get(inst: str) -> list[list[str]]:
            r = session.get(
                "https://www.okx.com/api/v5/market/candles",
                params={"instId": inst, "bar": bar, "limit": str(limit)},
                timeout=45,
            )
            r.raise_for_status()
            payload = r.json()
            if str(payload.get("code")) != "0":
                return []
            return list(reversed(payload.get("data") or []))

        u_rows = _get("BTC-USDT")
        e_rows = _get("BTC-EUR")
        by_e = {int(r[0]): r for r in e_rows}
        out: list[list[str]] = []
        for ur in u_rows:
            ts = int(ur[0])
            er = by_e.get(ts)
            if not er:
                continue
            bu = float(ur[4])
            be = float(er[4])
            if be <= 0 or bu <= 0:
                continue
            fx = bu / be
            out.append([str(ts), str(fx), str(fx), str(fx), str(fx), "0"])
        return out
    except Exception:
        return []


def load_or_build_eur_proxy(*, months: float = 14, force: bool = False) -> list[list[str]]:
    """Cache synthetic EURUSD (BTC-USDT/BTC-EUR) for backtests."""
    from .history import data_dir, fetch_history_candles

    ddir = data_dir()
    ddir.mkdir(parents=True, exist_ok=True)
    tag = str(months).replace(".", "p")
    path = ddir / f"EURUSD_proxy_BTC_1D_{tag}m.json"
    if path.exists() and not force:
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
            if rows:
                return rows
        except Exception:
            pass

    now_ms = int(time.time() * 1000)
    after_ms = now_ms - int(months * 30 * 24 * 3600 * 1000)
    print(f"[fetch] EURUSD proxy via BTC-USDT/BTC-EUR 1D months={months}")
    try:
        u = fetch_history_candles("BTC-USDT", "1D", after_ms=after_ms, limit=100)
        e = fetch_history_candles("BTC-EUR", "1D", after_ms=after_ms, limit=100)
    except Exception as ex:
        print(f"[fetch] eur proxy failed: {ex}")
        # short public fallback
        rows = fetch_eur_candles_public(bar="1D", limit=100)
        if rows:
            path.write_text(json.dumps(rows), encoding="utf-8")
        return rows

    by_e = {int(r[0]): r for r in e}
    out: list[list[str]] = []
    for ur in u:
        ts = int(ur[0])
        er = by_e.get(ts)
        if not er:
            continue
        try:
            bu = float(ur[4])
            be = float(er[4])
            if be <= 0 or bu <= 0:
                continue
            fx = bu / be
            out.append([str(ts), str(fx), str(fx), str(fx), str(fx), "0"])
        except Exception:
            continue
    path.write_text(json.dumps(out), encoding="utf-8")
    meta = {"n": len(out), "source": "BTC-USDT/BTC-EUR", "bar": "1D", "months": months}
    path.with_name(path.name.replace(".json", "_meta.json")).write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )
    return out


def _first_friday(year: int, month: int) -> int:
    from calendar import monthcalendar

    for week in monthcalendar(year, month):
        if week[4]:  # Friday
            return week[4]
    return 1


def _load_extra_news_windows() -> list[dict[str, Any]]:
    path = app_root() / "runs" / "news_windows.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return list(raw.get("windows") or raw if isinstance(raw, list) else [])
    except Exception:
        return []


def _in_padded_window(
    now: float,
    start: float,
    end: float,
    *,
    pad_min: int,
) -> bool:
    pad = max(0, int(pad_min)) * 60.0
    return (start - pad) <= now <= (end + pad)


def news_halt_now(ts: Optional[float] = None, *, pad_min: int = 45) -> tuple[bool, str]:
    """
    Force halt around high-impact USD releases (approx UTC).
    - NFP: first Friday of month 12:30–14:00 UTC (+ pad)
    - CPI-ish: mid-month weekday ~12:30 UTC (+ pad)
    - FOMC-ish: Wed 18–20 UTC late month (+ pad)
    - Optional explicit windows in runs/news_windows.json
    """
    now = float(ts or time.time())
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    # explicit windows: {"start_ts": ..., "end_ts": ...} or ISO strings
    for w in _load_extra_news_windows():
        try:
            a = w.get("start_ts") or w.get("start")
            b = w.get("end_ts") or w.get("end")
            if isinstance(a, str):
                a = datetime.fromisoformat(a.replace("Z", "+00:00")).timestamp()
            if isinstance(b, str):
                b = datetime.fromisoformat(b.replace("Z", "+00:00")).timestamp()
            if a is not None and b is not None and _in_padded_window(now, float(a), float(b), pad_min=pad_min):
                return True, str(w.get("name") or "custom_news")
        except Exception:
            continue

    # NFP first Friday ~12:30–14:00 UTC
    if dt.weekday() == 4:
        ff = _first_friday(dt.year, dt.month)
        if dt.day == ff:
            start = datetime(dt.year, dt.month, ff, 12, 30, tzinfo=timezone.utc).timestamp()
            end = datetime(dt.year, dt.month, ff, 14, 0, tzinfo=timezone.utc).timestamp()
            if _in_padded_window(now, start, end, pad_min=pad_min):
                return True, "NFP_window"

    # CPI / retail-ish mid-month US data dump ~12:30 UTC
    if 10 <= dt.day <= 15 and dt.weekday() < 5:
        start = datetime(dt.year, dt.month, dt.day, 12, 15, tzinfo=timezone.utc).timestamp()
        end = datetime(dt.year, dt.month, dt.day, 14, 0, tzinfo=timezone.utc).timestamp()
        if _in_padded_window(now, start, end, pad_min=pad_min):
            return True, "US_data_midmonth"

    # FOMC statement days are irregular — soft halt Wed 18–20 UTC late month
    if dt.weekday() == 2 and dt.day >= 15:
        start = datetime(dt.year, dt.month, dt.day, 18, 0, tzinfo=timezone.utc).timestamp()
        end = datetime(dt.year, dt.month, dt.day, 20, 0, tzinfo=timezone.utc).timestamp()
        if _in_padded_window(now, start, end, pad_min=pad_min):
            return True, "FOMC_approx"

    return False, ""


def session_lot_mult(session: str) -> float:
    """Asia / off-hours: cut size; London/overlap full size."""
    if session == "asia":
        return 0.5
    if session == "other":
        return 0.75
    return 1.0


def apply_session_lots(max_lots: int, session: str) -> int:
    lots = max(int(max_lots), 0)
    if lots <= 0:
        return 0
    m = session_lot_mult(session or "")
    if m >= 0.999:
        return lots
    return max(1, int(lots * m + 1e-9))


def nearest_psych_in_zone(
    lo: float,
    hi: float,
    *,
    prefer: Optional[float] = None,
    steps: tuple[float, ...] = (50.0, 100.0),
) -> Optional[float]:
    """Nearest $50/$100 level inside [lo, hi]; prefer closest to `prefer` if set."""
    if hi <= lo:
        return None
    cands: list[float] = []
    for s in steps:
        k0 = int(lo // s) - 1
        k1 = int(hi // s) + 2
        for k in range(k0, k1 + 1):
            px = k * s
            if lo - 1e-9 <= px <= hi + 1e-9:
                cands.append(float(px))
    if not cands:
        return None
    if prefer is None:
        return min(cands, key=lambda x: abs(x - (lo + hi) / 2))
    return min(cands, key=lambda x: abs(x - prefer))


def snap_entry_to_psych(
    entry: float,
    lo: float,
    hi: float,
    *,
    max_snap: float = 3.0,
) -> float:
    """If a psych level is in zone and within max_snap of entry, snap to it."""
    psych = nearest_psych_in_zone(lo, hi, prefer=entry)
    if psych is None:
        return entry
    if abs(psych - entry) <= max_snap and lo - 1e-9 <= psych <= hi + 1e-9:
        return round(psych, 1)
    return entry


def eur_candles_asof(eur_candles: list[list[str]], ts: float) -> list[list[str]]:
    """EUR rows with open time <= ts (oldest→newest)."""
    out: list[list[str]] = []
    for r in eur_candles or []:
        try:
            if int(float(r[0])) / 1000.0 <= ts + 1e-6:
                out.append(r)
        except Exception:
            continue
    return out


def gate_from_history(
    *,
    ts: float,
    eur_candles: Optional[list[list[str]]] = None,
    use_dxy: bool = True,
    use_news: bool = True,
) -> GateContext:
    """Build gate for a historical bar (backtest)."""
    rows = eur_candles_asof(eur_candles or [], ts) if use_dxy else None
    return build_gate_context(
        eur_candles=rows[-40:] if rows else ([] if use_dxy else None),
        ts=ts,
        use_dxy=use_dxy,
        use_news=use_news,
    )


def build_gate_context(
    *,
    client: Any = None,
    eur_candles: Optional[list[list[str]]] = None,
    ts: Optional[float] = None,
    use_dxy: bool = True,
    use_news: bool = True,
) -> GateContext:
    session = classify_session(ts)
    extra, aggressive = session_break_rules(session)
    bias, slope = "neutral", 0.0
    rows = eur_candles
    if use_dxy:
        if rows is None and client is not None:
            rows = fetch_eur_candles(client, bar="1D", limit=30)
        if rows:
            bias, slope = dxy_bias_from_eur_candles(rows)

    halt, reason = (False, "")
    if use_news:
        halt, reason = news_halt_now(ts)

    return GateContext(
        session=session,
        dxy_bias=bias,
        dxy_slope=slope,
        news_halt=halt,
        news_reason=reason,
        break_confirm_extra=extra,
        allow_aggressive_break=aggressive,
        updated_at=time.time(),
        detail={"eur_bars": len(rows or [])},
    )


def channel_allowed_by_dxy(kind: str, bias: str) -> bool:
    """channel_up needs long_gold or neutral; channel_down needs short_gold or neutral."""
    if bias == "neutral":
        return True
    if kind == "channel_up":
        return bias != "short_gold"
    if kind == "channel_down":
        return bias != "long_gold"
    return True


def is_psych_level(px: float, *, step: float = 50.0, tol: float = 1.5) -> bool:
    """Near $50 / $100 round numbers."""
    for s in (50.0, 100.0):
        nearest = round(px / s) * s
        if abs(px - nearest) <= tol:
            return True
    return abs(px - round(px / step) * step) <= tol


def prefer_psych_orders(orders: list, *, keep_min: int = 2) -> list:
    """Keep psych-level orders first; fill with others up to original size preference."""
    if not orders:
        return orders
    psych = [o for o in orders if is_psych_level(float(o.px))]
    other = [o for o in orders if not is_psych_level(float(o.px))]
    if not psych:
        return orders
    # prefer all psych + enough others to preserve roughly original count
    max_n = max(len(orders), keep_min)
    need = max(0, max_n - len(psych))
    return psych + other[:need]


def rank_orders_psych_first(orders: list) -> list:
    """Stable sort: psych levels first (for dense ladders)."""
    return sorted(orders, key=lambda o: (0 if is_psych_level(float(o.px)) else 1, abs(float(o.px))))
