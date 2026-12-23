"""Trade swings inside a detected sideways box: long near floor, short near ceiling."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from .box import Box, scan_boxes


@dataclass
class BoxSwingResult:
    params: dict[str, Any]
    equity0: float
    equity1: float
    ret_pct: float
    max_dd_pct: float
    trades: int
    wins: int
    fee_paid: float
    boxes_seen: int
    boxes_traded: int
    breakouts: int
    hours: int
    sharpe_like: float
    calmar_like: float
    fills: int

    def score(self) -> float:
        return self.ret_pct / max(self.max_dd_pct, 0.01)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.score()
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        return d


def run_box_swing(
    candles: list[list[str]],
    *,
    lookback: int = 48,
    max_width_pct: float = 2.5,
    min_width_pct: float = 0.4,
    entry_zone: float = 0.2,
    exit_zone: float = 0.2,
    lever: float = 2.0,
    margin: float = 100.0,
    fee_rate: float = 0.0005,
    ct_val: float = 0.001,
    break_buffer_pct: float = 0.05,
    touch_tol: float = 0.15,
    min_touches: int = 2,
    max_atr_ratio: float = 0.85,
    bar_minutes: int = 60,
    one_position: bool = True,
) -> BoxSwingResult:
    """
    Inside an active box:
      - buy (long) when price enters lower entry_zone of the box
      - close / flip short when price enters upper exit_zone
      - short when price enters upper entry_zone
      - cover / flip long when price enters lower exit_zone
    On box breakout: flatten immediately (taker fee).
    Position size from margin * lever notional.
    """
    boxes = scan_boxes(
        candles,
        lookback=lookback,
        max_width_pct=max_width_pct,
        min_width_pct=min_width_pct,
        touch_tol=touch_tol,
        min_touches=min_touches,
        break_buffer_pct=break_buffer_pct,
        max_atr_ratio=max_atr_ratio,
    )
    # map bar -> active box for quick lookup
    bar_box: dict[int, Box] = {}
    for b in boxes:
        for i in range(b.start_i, min(b.end_i, len(candles))):
            bar_box[i] = b

    equity = margin
    peak = margin
    max_dd = 0.0
    fee_paid = 0.0
    trades = 0
    wins = 0
    fills = 0
    breakouts = 0
    boxes_traded_ids: set[tuple[int, float, float]] = set()
    pos = 0.0  # +long contracts / -short
    entry_px = 0.0
    equity_series: list[float] = []

    start_i = lookback + 2
    for i in range(start_i, len(candles)):
        o, h, l, c = map(float, candles[i][1:5])
        box = bar_box.get(i)

        mtm = pos * ct_val * (c - entry_px) if pos != 0 else 0.0
        eq_mark = equity + mtm
        peak = max(peak, eq_mark)
        dd = (peak - eq_mark) / peak * 100 if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
        equity_series.append(eq_mark)

        def flatten(px: float, reason: str = "") -> None:
            nonlocal pos, entry_px, equity, fee_paid, trades, wins, fills, breakouts
            if pos == 0:
                return
            pnl = pos * ct_val * (px - entry_px)
            fee = abs(pos) * ct_val * px * fee_rate
            fee_paid += fee
            equity += pnl - fee
            trades += 1
            fills += 1
            if pnl - fee > 0:
                wins += 1
            if reason == "break":
                breakouts += 1
            pos = 0.0
            entry_px = 0.0

        def open_pos(side: int, px: float, b: Box) -> None:
            """side: +1 long, -1 short."""
            nonlocal pos, entry_px, equity, fee_paid, fills
            notional = margin * lever
            qty = max(1.0, notional / (px * ct_val))
            pos = side * qty
            entry_px = px
            fee = qty * ct_val * px * fee_rate
            fee_paid += fee
            equity -= fee
            fills += 1
            boxes_traded_ids.add((b.start_i, b.low, b.high))

        if box is None:
            # no box — if somehow still in pos from expired mapping, hold until natural end
            continue

        # breakout flatten (use wick)
        pad = box.width * break_buffer_pct
        if h > box.high + pad or l < box.low - pad:
            flatten(c, reason="break")
            continue

        lower_entry = box.low + box.width * entry_zone
        upper_entry = box.high - box.width * entry_zone
        lower_exit = box.low + box.width * exit_zone
        upper_exit = box.high - box.width * exit_zone

        # Manage exits first
        if pos > 0 and h >= upper_exit:
            flatten(min(h, box.high), reason="tp")
        elif pos < 0 and l <= lower_exit:
            flatten(max(l, box.low), reason="tp")

        # Entries / flips
        if l <= lower_entry:
            if pos < 0:
                flatten(max(l, box.low), reason="flip")
            if pos == 0 or (not one_position and pos <= 0):
                if pos == 0:
                    open_pos(+1, max(l, box.low), box)
        if h >= upper_entry:
            if pos > 0:
                flatten(min(h, box.high), reason="flip")
            if pos == 0 or (not one_position and pos >= 0):
                if pos == 0:
                    open_pos(-1, min(h, box.high), box)

    # EOD flatten
    if pos != 0:
        last = float(candles[-1][4])
        pnl = pos * ct_val * (last - entry_px)
        fee = abs(pos) * ct_val * last * fee_rate
        fee_paid += fee
        equity += pnl - fee
        trades += 1
        fills += 1
        if pnl - fee > 0:
            wins += 1
        pos = 0.0

    ret_pct = (equity - margin) / margin * 100 if margin else 0.0
    rets = []
    for a, b in zip(equity_series, equity_series[1:]):
        if a > 0:
            rets.append((b - a) / a)
    if len(rets) > 2:
        mean = sum(rets) / len(rets)
        var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
        std = var**0.5
        bars_year = 365 * 24 * 60 / bar_minutes
        sharpe = (mean / std) * (bars_year**0.5) if std > 1e-12 else 0.0
    else:
        sharpe = 0.0
    calmar = ret_pct / max_dd if max_dd > 1e-6 else (ret_pct if ret_pct > 0 else 0.0)

    return BoxSwingResult(
        params={
            "lookback": lookback,
            "max_width_pct": max_width_pct,
            "min_width_pct": min_width_pct,
            "entry_zone": entry_zone,
            "exit_zone": exit_zone,
            "lever": lever,
            "margin": margin,
            "fee_rate": fee_rate,
            "break_buffer_pct": break_buffer_pct,
            "max_atr_ratio": max_atr_ratio,
            "bar_minutes": bar_minutes,
        },
        equity0=margin,
        equity1=equity,
        ret_pct=ret_pct,
        max_dd_pct=max_dd,
        trades=trades,
        wins=wins,
        fee_paid=fee_paid,
        boxes_seen=len(boxes),
        boxes_traded=len(boxes_traded_ids),
        breakouts=breakouts,
        hours=int((len(candles) - start_i) * bar_minutes / 60),
        sharpe_like=sharpe,
        calmar_like=calmar,
        fills=fills,
    )


def latest_box_signal(
    candles: list[list[str]],
    **kwargs: Any,
) -> dict[str, Any]:
    """Live helper: current box + suggested action from last close."""
    lookback = int(kwargs.get("lookback", 48))
    entry_zone = float(kwargs.get("entry_zone", 0.2))
    detect_keys = {
        "lookback",
        "max_width_pct",
        "min_width_pct",
        "touch_tol",
        "min_touches",
        "break_buffer_pct",
        "min_box_bars",
        "cooldown_bars",
        "atr_short",
        "atr_long",
        "max_atr_ratio",
    }
    detect_kwargs = {k: v for k, v in kwargs.items() if k in detect_keys}
    boxes = scan_boxes(candles, **detect_kwargs)
    if not boxes:
        return {"box": None, "action": "flat", "reason": "no_box"}
    box = boxes[-1]
    last_i = len(candles) - 1
    if box.broken and box.end_i < last_i:
        return {"box": box.to_dict(), "action": "flat", "reason": "box_broken"}
    # Prefer an unbroken / still-active box if present
    live = [b for b in boxes if not b.broken and b.end_i >= last_i - 2]
    if live:
        box = live[-1]
    elif box.broken:
        return {"box": box.to_dict(), "action": "flat", "reason": "box_broken"}

    c = float(candles[-1][4])
    lower_entry = box.low + box.width * entry_zone
    upper_entry = box.high - box.width * entry_zone
    mid = box.mid
    if c <= lower_entry:
        action = "long"
    elif c >= upper_entry:
        action = "short"
    elif c < mid:
        action = "hold_bias_long"
    else:
        action = "hold_bias_short"
    return {
        "box": box.to_dict(),
        "last": c,
        "lower_entry": lower_entry,
        "upper_entry": upper_entry,
        "action": action,
    }
