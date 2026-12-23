"""Unified book: dense on range boxes, trend swing on SMA-tagged trend boxes.

Trend start is judged by structure+SMA (tag_trend_boxes), NOT by dense breakout.
  - no trend tag (range) → dense edge ladder, TP points, break flattens
  - kind=up → long-only support-zone swing
  - kind=down → short-only resistance-zone swing
One account, one box at a time — no dual-strategy order fight.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from .box import Box
from .box_dense import _levels
from .box_trend import tag_trend_boxes
from .box_v2 import scan_boxes_v2


@dataclass
class _Lot:
    side: int
    entry: float
    qty: float
    tp: float
    sl: float
    tag: str  # dense|trend


@dataclass
class BoxUnifiedResult:
    params: dict[str, Any]
    equity0: float
    equity1: float
    ret_pct: float
    max_dd_pct: float
    trades: int
    wins: int
    fee_paid: float
    tp_hits: int
    sl_hits: int
    dense_trades: int
    trend_trades: int
    breakout_entries: int
    boxes_seen: int
    boxes_traded: int
    n_range_boxes: int
    n_trend_boxes: int
    fills: int
    hours: int
    sharpe_like: float = 0.0
    calmar_like: float = 0.0
    avg_hold_bars: float = 0.0
    win_rate: float = 0.0
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.ret_pct / max(self.max_dd_pct, 0.01)
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        self.score = d["score"]
        self.win_rate = d["win_rate"]
        return d


def run_box_unified(
    candles: list[list[str]],
    *,
    boxes: Optional[list[Box]] = None,
    level_tol: float = 8.0,
    min_tests: int = 3,
    max_er: float = 0.40,
    max_width_pct: float = 2.5,
    max_width: float = 50.0,
    min_edge_buf: float = 0.18,
    require_reject: bool = True,
    min_reject: int = 1,
    min_box_width: float = 20.0,
    min_trend_box_width: float = 18.0,
    break_buffer_pct: float = 0.02,
    # trend judgment
    sma_n: int = 48,
    min_slope: float = 0.005,  # SMA rel move to call trend (else range/dense)
    # dense (range boxes)
    step: float = 1.0,
    take_profit: float = 10.0,
    edge_frac: float = 0.35,
    max_dense_lots: int = 3,
    # trend swing (SMA-tagged up/down boxes)
    trend_entry_frac: float = 0.25,
    trend_tp_frac: float = 0.45,
    rail_buffer: float = 1.0,
    max_trend_lots: int = 1,
    # money
    lever: float = 20.0,
    margin: float = 300.0,
    fee_rate: float = 0.0002,
    ct_val: float = 0.001,
    bar_minutes: int = 60,
) -> BoxUnifiedResult:
    if boxes is None:
        boxes = scan_boxes_v2(
            candles,
            level_tol=level_tol,
            min_tests_each=min_tests,
            max_er=max_er,
            max_width_pct=max_width_pct,
            max_width=max_width,
            require_reject=require_reject,
            min_reject_each=min_reject,
            min_edge_buf=min_edge_buf,
            break_buffer_pct=break_buffer_pct,
        )
    boxes = [b for b in boxes if b.width >= min(min_box_width, min_trend_box_width)]
    for b in boxes:
        b.kind = "flat"
    tagged = tag_trend_boxes(candles, boxes, sma_n=sma_n, min_slope=min_slope)
    trend_keys = {id(b) for b in tagged}
    for b in boxes:
        if id(b) not in trend_keys:
            b.kind = "flat"
        if b.kind in ("up", "down") and b.width < min_trend_box_width:
            b.kind = "flat"
        if b.kind == "flat" and b.width < min_box_width:
            b.kind = "skip"

    bar_box: dict[int, Box] = {}
    for b in boxes:
        if b.kind == "skip":
            continue
        trade_from = b.detect_i if b.detect_i >= 0 else b.start_i
        for i in range(max(trade_from, b.start_i), min(b.end_i, len(candles))):
            bar_box[i] = b

    n_trend = sum(1 for b in boxes if b.kind in ("up", "down"))
    n_range = sum(1 for b in boxes if b.kind == "flat")

    equity = margin
    peak = margin
    max_dd = 0.0
    fee_paid = 0.0
    trades = wins = fills = tp_hits = sl_hits = 0
    dense_trades = trend_trades = breakout_entries = 0
    hold_sum = 0.0
    lots: list[_Lot] = []
    lot_open_i: list[int] = []
    occupied: set[float] = set()
    boxes_traded: set[tuple] = set()
    equity_series: list[float] = []
    notional = margin * lever

    start_i = 26
    prev_close = float(candles[start_i - 1][4]) if start_i else float(candles[0][4])
    active_box_id: Optional[tuple] = None
    buy_levels: list[float] = []
    sell_levels: list[float] = []
    trend_filled = False

    def mtm(px: float) -> float:
        return sum(L.side * L.qty * ct_val * (px - L.entry) for L in lots)

    def lot_qty(scale: float = 1.0) -> float:
        px = float(candles[i][4])
        return max(1.0, (notional / max(max_dense_lots, 1)) / (px * ct_val) * scale)

    def close_at(idx: int, px: float, reason: str) -> None:
        nonlocal equity, fee_paid, trades, wins, fills, tp_hits, sl_hits, hold_sum
        nonlocal dense_trades, trend_trades
        L = lots.pop(idx)
        opened = lot_open_i.pop(idx)
        if L.tag == "dense":
            occupied.discard(round(L.entry, 1))
            dense_trades += 1
        else:
            trend_trades += 1
        pnl = L.side * L.qty * ct_val * (px - L.entry)
        fee = L.qty * ct_val * px * fee_rate
        fee_paid += fee
        equity += pnl - fee
        trades += 1
        fills += 1
        hold_sum += max(0, i - opened)
        if pnl - fee > 0:
            wins += 1
        if reason == "tp":
            tp_hits += 1
        elif reason == "sl":
            sl_hits += 1

    def flatten_all(px: float, reason: str) -> None:
        while lots:
            close_at(0, px, reason)

    def open_dense(side: int, px: float, level: float, hi: float, lo: float, box: Box) -> None:
        nonlocal fills, fee_paid, equity
        if len([L for L in lots if L.tag == "dense"]) >= max_dense_lots:
            return
        lv = round(level, 1)
        if lv in occupied:
            return
        tp = px + take_profit if side > 0 else px - take_profit
        if side > 0 and tp > hi + 1e-9:
            return
        if side < 0 and tp < lo - 1e-9:
            return
        qty = lot_qty(1.0)
        fee = qty * ct_val * px * fee_rate
        fee_paid += fee
        equity -= fee
        sl = lo - box.width * break_buffer_pct if side > 0 else hi + box.width * break_buffer_pct
        lots.append(_Lot(side=side, entry=px, qty=qty, tp=tp, sl=sl, tag="dense"))
        lot_open_i.append(i)
        occupied.add(lv)
        fills += 1
        boxes_traded.add((box.start_i, "dense", round(lo, 1), round(hi, 1)))

    def open_trend(side: int, px: float, tp: float, sl: float, box: Box) -> None:
        nonlocal fills, fee_paid, equity, trend_filled, breakout_entries
        if len([L for L in lots if L.tag == "trend"]) >= max_trend_lots:
            return
        # size like one dense slice (same book risk unit)
        qty = lot_qty(1.0)
        fee = qty * ct_val * px * fee_rate
        fee_paid += fee
        equity -= fee
        lots.append(_Lot(side=side, entry=px, qty=qty, tp=tp, sl=sl, tag="trend"))
        lot_open_i.append(i)
        fills += 1
        trend_filled = True
        breakout_entries += 1  # counted as trend entries
        boxes_traded.add((box.start_i, "trend", round(box.low, 1), round(box.high, 1)))

    for i in range(start_i, len(candles)):
        _o, h, l, c = map(float, candles[i][1:5])
        eq_mark = equity + mtm(c)
        peak = max(peak, eq_mark)
        max_dd = max(max_dd, (peak - eq_mark) / peak * 100 if peak > 0 else 0.0)
        equity_series.append(eq_mark)

        box = bar_box.get(i)
        if box is None:
            if lots:
                flatten_all(c, "sl")
            prev_close = c
            active_box_id = None
            buy_levels, sell_levels = [], []
            trend_filled = False
            continue

        lo, hi = box.bounds_at(i)
        width = max(hi - lo, 1e-9)
        mid = (hi + lo) / 2.0
        is_trend = box.kind in ("up", "down")
        bid = (box.start_i, box.kind or "flat")
        switched = bid != active_box_id
        if switched:
            if lots:
                flatten_all(c, "sl")
            active_box_id = bid
            occupied.clear()
            buy_levels, sell_levels = [], []
            trend_filled = False

        pad = width * break_buffer_pct
        if h > hi + pad or l < lo - pad:
            if lots:
                flatten_all(c, "sl")
            prev_close = c
            continue

        # --- manage exits ---
        j = len(lots) - 1
        while j >= 0:
            L = lots[j]
            if L.side > 0:
                if L.tp > 0 and h >= L.tp:
                    close_at(j, L.tp, "tp")
                elif l <= L.sl:
                    close_at(j, L.sl, "sl")
            else:
                if L.tp > 0 and l <= L.tp:
                    close_at(j, L.tp, "tp")
                elif h >= L.sl:
                    close_at(j, L.sl, "sl")
            j -= 1

        if is_trend:
            # SMA-judged trend box: one-sided swing entry
            if not trend_filled and not lots:
                ef = min(max(trend_entry_frac, 0.12), 0.45)
                tf = min(max(trend_tp_frac, 0.25), 1.0)
                if box.kind == "up":
                    zone_hi = lo + width * ef
                    tp = min(hi - rail_buffer, lo + width * tf)
                    sl = lo - pad
                    if l <= zone_hi and tp > zone_hi:
                        fill = min(max(c, lo), zone_hi)
                        if fill < tp:
                            open_trend(+1, fill, tp, sl, box)
                else:
                    zone_lo = hi - width * ef
                    tp = max(lo + rail_buffer, hi - width * tf)
                    sl = hi + pad
                    if h >= zone_lo and tp < zone_lo:
                        fill = max(min(c, hi), zone_lo)
                        if fill > tp:
                            open_trend(-1, fill, tp, sl, box)
        else:
            # range box: dense ladder
            if switched or not buy_levels:
                ef = min(max(edge_frac, 0.15), 0.5)
                all_lv = _levels(lo, hi, step)
                buy_ceil = lo + width * ef
                sell_floor = hi - width * ef
                buy_levels = [
                    lv
                    for lv in all_lv
                    if lv <= buy_ceil + 1e-9 and lv < mid and lv + take_profit <= hi + 1e-9
                ]
                sell_levels = [
                    lv
                    for lv in all_lv
                    if lv >= sell_floor - 1e-9 and lv > mid and lv - take_profit >= lo - 1e-9
                ]
            for lv in buy_levels:
                if prev_close > lv >= l:
                    open_dense(+1, lv, lv, hi, lo, box)
            for lv in sell_levels:
                if prev_close < lv <= h:
                    open_dense(-1, lv, lv, hi, lo, box)

        prev_close = c

    if lots:
        flatten_all(float(candles[-1][4]), "sl")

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

    res = BoxUnifiedResult(
        params={
            "strategy": "box_unified",
            "mode": "range_dense_trend_sma",
            "sma_n": sma_n,
            "min_slope": min_slope,
            "take_profit": take_profit,
            "edge_frac": edge_frac,
            "max_dense_lots": max_dense_lots,
            "trend_entry_frac": trend_entry_frac,
            "trend_tp_frac": trend_tp_frac,
            "max_trend_lots": max_trend_lots,
            "lever": lever,
            "margin": margin,
            "min_box_width": min_box_width,
            "min_trend_box_width": min_trend_box_width,
        },
        equity0=margin,
        equity1=equity,
        ret_pct=ret_pct,
        max_dd_pct=max_dd,
        trades=trades,
        wins=wins,
        fee_paid=fee_paid,
        tp_hits=tp_hits,
        sl_hits=sl_hits,
        dense_trades=dense_trades,
        trend_trades=trend_trades,
        breakout_entries=breakout_entries,
        boxes_seen=len([b for b in boxes if b.kind != "skip"]),
        boxes_traded=len(boxes_traded),
        n_range_boxes=n_range,
        n_trend_boxes=n_trend,
        fills=fills,
        hours=int((len(candles) - start_i) * bar_minutes / 60),
        sharpe_like=sharpe,
        calmar_like=ret_pct / max_dd if max_dd > 1e-6 else (ret_pct if ret_pct > 0 else 0.0),
        avg_hold_bars=(hold_sum / trades) if trades else 0.0,
    )
    res.to_dict()
    return res
