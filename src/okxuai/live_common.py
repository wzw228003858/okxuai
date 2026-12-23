"""Shared helpers for live box traders (dense / trend)."""
from __future__ import annotations

import time
from typing import Any, Optional


def bar_duration_ms(bar: str) -> int:
    s = (bar or "1H").strip()
    if len(s) < 2:
        return 3_600_000
    unit = s[-1]
    try:
        n = int(s[:-1] or "1")
    except ValueError:
        return 3_600_000
    if unit == "m":
        return n * 60_000
    if unit in ("H", "h"):
        return n * 3_600_000
    if unit in ("D", "d"):
        return n * 86_400_000
    if unit in ("W", "w"):
        return n * 7 * 86_400_000
    if unit == "M":
        return n * 30 * 86_400_000
    return 3_600_000


def closed_candles_only(
    candles: list[list[str]],
    bar: str,
    *,
    now_ms: Optional[int] = None,
) -> list[list[str]]:
    """Drop the tip candle if it has not finished (avoid look-ahead in live detect)."""
    if not candles:
        return candles
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    dur = bar_duration_ms(bar)
    try:
        last_ts = int(float(candles[-1][0]))
    except (TypeError, ValueError):
        return candles
    if now < last_ts + dur:
        return candles[:-1]
    return candles


def contracts_per_lot(
    *,
    last: float,
    margin_usdt: float,
    lever: float,
    max_lots: int,
    ct_val: float,
    min_sz: float = 1.0,
) -> int:
    """Match backtest sizing: (margin*lever/max_lots)/(px*ctVal), floored at minSz."""
    lots = max(int(max_lots), 1)
    if last <= 0 or ct_val <= 0 or margin_usdt <= 0 or lever <= 0:
        return max(1, int(min_sz))
    notional_per = (margin_usdt * lever) / lots
    raw = notional_per / (last * ct_val)
    return max(int(min_sz), int(raw))


LEVER_FULL = 20.0


def contracts_full_lever_safe(
    *,
    last: float,
    sl_px: float,
    equity_usdt: float,
    max_lots: int,
    ct_val: float,
    min_sz: float = 1.0,
    lever: float = LEVER_FULL,
    mmr: float = 0.005,
    margin_usage: float = 0.92,
    max_equity_loss: float = 0.85,
) -> int:
    """
    Size at full `lever` (default 20x) using available equity, clipped so that
    hitting structure SL cannot wipe the account (approx anti-liquidation).

    - Full notional = equity * margin_usage * lever
    - Risk cap: |last-sl|/last * notional <= equity * max_equity_loss
    - Also require SL distance < liquidation cushion (1/lever - mmr) when possible;
      if SL is beyond liq distance, shrink notional so SL loss stays within equity.
    """
    lots = max(int(max_lots), 1)
    eq = max(0.0, float(equity_usdt))
    if last <= 0 or ct_val <= 0 or eq <= 0 or lever <= 0:
        return max(1, int(min_sz))

    lever = min(max(float(lever), 1.0), LEVER_FULL)
    used = eq * min(max(float(margin_usage), 0.1), 1.0)
    full_notional = used * lever

    sl_dist = abs(float(last) - float(sl_px)) if sl_px and sl_px > 0 else 0.0
    sl_frac = sl_dist / last if last > 0 else 0.0
    # theoretical liq move fraction (rough)
    liq_frac = max(1.0 / lever - float(mmr), 0.015)

    if sl_frac <= 1e-9:
        # no SL → size as if stop at 70% of liq cushion
        sl_frac = liq_frac * 0.70

    # loss at SL for notional N: N * sl_frac
    max_n_by_risk = (eq * float(max_equity_loss)) / max(sl_frac, 1e-9)
    notional = min(full_notional, max_n_by_risk)

    # per-lot slice of book
    notional_per = notional / lots
    raw = notional_per / (last * ct_val)
    return max(int(min_sz), int(raw))


def structure_sl_px(state: Any, *, side: str, last: float) -> float:
    """Structure break stop used for attachAlgo / sizing (pad = 2% of width)."""
    try:
        width = float(state.width()) if hasattr(state, "width") else 0.0
        lo = float(getattr(state, "pred_low", 0) or 0)
        hi = float(getattr(state, "pred_high", 0) or 0)
    except Exception:
        return float(last)
    pad = max(width * 0.02, 0.5) if width > 0 else max(abs(last) * 0.002, 0.5)
    if side == "buy":
        return round(lo - pad, 1) if lo > 0 else round(last * (1 - 1 / LEVER_FULL), 1)
    return round(hi + pad, 1) if hi > 0 else round(last * (1 + 1 / LEVER_FULL), 1)


def structure_tp_px(
    state: Any,
    *,
    side: str,
    last: float,
    tp_frac: float = 0.65,
    take_profit: float = 10.0,
) -> float:
    """Dynamic take-profit from current rails (channel far-rail frac / dense opposite edge)."""
    try:
        lo = float(getattr(state, "pred_low", 0) or 0)
        hi = float(getattr(state, "pred_high", 0) or 0)
        width = max(hi - lo, 1e-6)
        kind = getattr(state, "kind", None)
        is_channel = bool(getattr(kind, "is_channel", False))
    except Exception:
        return float(last)
    if hi <= lo:
        return float(last)
    frac = min(max(float(tp_frac), 0.35), 0.95)
    if is_channel:
        if side == "buy":
            tp = round(min(hi - 1.0, lo + width * frac), 1)
            if tp <= last:
                tp = round(last + max(float(take_profit), width * 0.35), 1)
            return tp
        tp = round(max(lo + 1.0, hi - width * frac), 1)
        if tp >= last:
            tp = round(last - max(float(take_profit), width * 0.35), 1)
        return tp
    # dense: target opposite rail (fade)
    if side == "buy":
        return round(max(last + 0.5, hi - 1.0), 1)
    return round(min(last - 0.5, lo + 1.0), 1)


def rails_moved(prev: Any, nxt: Any, *, eps: float = 0.5) -> bool:
    """True when living pred rails shifted enough to refresh TP/SL / pending entries."""
    try:
        return (
            abs(float(getattr(prev, "pred_low", 0) or 0) - float(getattr(nxt, "pred_low", 0) or 0))
            >= eps
            or abs(float(getattr(prev, "pred_high", 0) or 0) - float(getattr(nxt, "pred_high", 0) or 0))
            >= eps
        )
    except Exception:
        return False
