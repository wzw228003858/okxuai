"""Dense limit ladder inside a sideways box: +6pt TP, box-break SL."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional

from .box import Box, scan_boxes

BoxScanner = Callable[..., list[Box]]


@dataclass
class Lot:
    side: int  # +1 long, -1 short
    entry: float
    qty: float
    tp: float


@dataclass
class BoxDenseResult:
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
    boxes_seen: int
    boxes_traded: int
    fills: int
    hours: int
    sharpe_like: float
    calmar_like: float
    avg_hold_bars: float = 0.0

    def score(self) -> float:
        return self.ret_pct / max(self.max_dd_pct, 0.01)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.score()
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        return d


def _levels(low: float, high: float, step: float) -> list[float]:
    if step <= 0 or high <= low:
        return []
    out = []
    x = low
    # align to step grid from low
    while x <= high + 1e-9:
        out.append(round(x, 1))
        x += step
    if not out or out[-1] < high - 1e-9:
        out.append(round(high, 1))
    # unique sorted
    return sorted(set(out))


def run_box_dense(
    candles: list[list[str]],
    *,
    lookback: int = 24,
    max_width_pct: float = 3.0,
    min_width_pct: float = 0.4,
    step: float = 1.0,
    take_profit: float = 6.0,
    lever: float = 2.0,
    margin: float = 100.0,
    fee_rate: float = 0.0002,
    ct_val: float = 0.001,
    break_buffer_pct: float = 0.02,
    max_atr_ratio: float = 0.95,
    max_lots: int = 20,
    bar_minutes: int = 60,
    touch_tol: float = 0.15,
    min_touches: int = 2,
    boxes: Optional[list[Box]] = None,
    box_scanner: Optional[BoxScanner] = None,
    box_scanner_kwargs: Optional[dict[str, Any]] = None,
    edge_frac: float = 0.5,
    # edge_frac=0.5 → buy below mid / sell above mid (default)
    # edge_frac=0.35 → only lower 35% / upper 35% of box
    # stress / realism
    slippage_pts: float = 0.0,  # adverse pts on entry & break fills
    break_fee_rate: Optional[float] = None,  # None → fee_rate; use ~0.0005 for taker
    break_fill: str = "close",  # close | adverse (wick against position)
    max_fills_per_bar: int = 0,  # 0 = unlimited ladder fills per bar
) -> BoxDenseResult:
    """
    Inside each live box, dense ladder every `step` points:
      - levels below mid → BUY only, TP = entry + take_profit (default 6)
      - levels above mid → SELL only, TP = entry - take_profit
      - at most one open lot per level
      - box breakout → flatten all (stop)

    Pass `boxes` or `box_scanner` to swap detection (v1 scan_boxes vs v2).
    Trading starts from each box's detect_i when set (second-test gate for v2).
    """
    if boxes is None:
        scanner = box_scanner or scan_boxes
        kw = dict(box_scanner_kwargs or {})
        if box_scanner is None:
            kw.setdefault("lookback", lookback)
            kw.setdefault("max_width_pct", max_width_pct)
            kw.setdefault("min_width_pct", min_width_pct)
            kw.setdefault("touch_tol", touch_tol)
            kw.setdefault("min_touches", min_touches)
            kw.setdefault("break_buffer_pct", break_buffer_pct)
            kw.setdefault("max_atr_ratio", max_atr_ratio)
        boxes = scanner(candles, **kw)
    bar_box: dict[int, Box] = {}
    for b in boxes:
        trade_from = b.detect_i if b.detect_i >= 0 else b.start_i
        for i in range(max(trade_from, b.start_i), min(b.end_i, len(candles))):
            bar_box[i] = b

    equity = margin
    peak = margin
    max_dd = 0.0
    fee_paid = 0.0
    trades = 0
    wins = 0
    fills = 0
    tp_hits = 0
    sl_hits = 0
    lots: list[Lot] = []
    hold_bars_sum = 0.0
    lot_open_i: list[int] = []
    lot_levels: list[float] = []  # parallel to lots
    occupied: set[float] = set()
    boxes_traded: set[tuple[int, float, float]] = set()
    equity_series: list[float] = []

    notional = margin * lever
    start_i = lookback + 2
    prev_close = float(candles[start_i - 1][4]) if start_i > 0 else float(candles[0][4])
    active_box_id: Optional[tuple[int, float, float]] = None
    buy_levels: list[float] = []
    sell_levels: list[float] = []

    def mtm_now(px: float) -> float:
        return sum(lot.side * lot.qty * ct_val * (px - lot.entry) for lot in lots)

    def close_lot(idx: int, px: float, reason: str, *, fee_mult: float = 1.0) -> None:
        nonlocal equity, fee_paid, trades, wins, fills, tp_hits, sl_hits, hold_bars_sum
        lot = lots.pop(idx)
        opened = lot_open_i.pop(idx)
        lv = lot_levels.pop(idx)
        occupied.discard(lv)
        pnl = lot.side * lot.qty * ct_val * (px - lot.entry)
        fr = fee_rate if reason != "sl" else (break_fee_rate if break_fee_rate is not None else fee_rate)
        # TP keeps maker fee; SL/break may use taker rate
        if reason == "tp":
            fr = fee_rate
        fee = lot.qty * ct_val * px * fr * fee_mult
        fee_paid += fee
        equity += pnl - fee
        trades += 1
        fills += 1
        hold_bars_sum += max(0, i - opened)
        if pnl - fee > 0:
            wins += 1
        if reason == "tp":
            tp_hits += 1
        elif reason == "sl":
            sl_hits += 1

    def flatten_all(px: float, reason: str) -> None:
        while lots:
            close_lot(0, px, reason)

    def flatten_break(h_: float, l_: float, c_: float) -> None:
        """Close all lots on box break with optional adverse wick pricing."""
        while lots:
            lot = lots[0]
            if break_fill == "adverse":
                # long stopped by down-break → worse at low; short by up-break → worse at high
                if lot.side > 0:
                    px = min(c_, l_) - slippage_pts
                else:
                    px = max(c_, h_) + slippage_pts
            else:
                px = c_
                if lot.side > 0:
                    px = c_ - slippage_pts
                else:
                    px = c_ + slippage_pts
            close_lot(0, px, "sl")

    def open_lot(side: int, px: float, level: float, box: Box, hi: float, lo: float) -> None:
        nonlocal fills, fee_paid, equity
        if len(lots) >= max_lots:
            return
        if level in occupied:
            return
        fill_px = px + slippage_pts if side > 0 else px - slippage_pts
        tp = fill_px + take_profit if side > 0 else fill_px - take_profit
        if side > 0 and tp > hi + 1e-9:
            return
        if side < 0 and tp < lo - 1e-9:
            return
        qty = max(1.0, (notional / max_lots) / (fill_px * ct_val))
        fee = qty * ct_val * fill_px * fee_rate
        fee_paid += fee
        equity -= fee
        lots.append(Lot(side=side, entry=fill_px, qty=qty, tp=tp))
        lot_open_i.append(i)
        lot_levels.append(level)
        occupied.add(level)
        fills += 1
        boxes_traded.add((box.start_i, round(lo, 1), round(hi, 1)))

    for i in range(start_i, len(candles)):
        _o, h, l, c = map(float, candles[i][1:5])
        box = bar_box.get(i)

        eq_mark = equity + mtm_now(c)
        peak = max(peak, eq_mark)
        max_dd = max(max_dd, (peak - eq_mark) / peak * 100 if peak > 0 else 0.0)
        equity_series.append(eq_mark)

        if box is None:
            if lots:
                flatten_all(c, "sl")
            prev_close = c
            active_box_id = None
            buy_levels, sell_levels = [], []
            continue

        lo, hi = box.bounds_at(i)
        width = max(hi - lo, 1e-9)
        mid = (hi + lo) / 2.0
        is_chan = box.kind in ("up", "down") or abs(box.slope_low) > 1e-12
        bid = (box.start_i, box.kind or "flat")
        switched = bid != active_box_id
        if switched:
            if lots:
                flatten_all(c, "sl")
            active_box_id = bid
            occupied.clear()
            buy_levels, sell_levels = [], []

        if is_chan or switched or not buy_levels:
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
            # rising channel → buy dips; falling → sell rallies
            if box.kind == "up":
                sell_levels = []
            elif box.kind == "down":
                buy_levels = []

        pad = width * break_buffer_pct
        broke = h > hi + pad or l < lo - pad

        # TP before break flatten (same-bar: allow reachable TPs to book)
        j = len(lots) - 1
        while j >= 0:
            lot = lots[j]
            if lot.side > 0 and h >= lot.tp:
                close_lot(j, lot.tp, "tp")
            elif lot.side < 0 and l <= lot.tp:
                close_lot(j, lot.tp, "tp")
            j -= 1

        if broke:
            flatten_break(h, l, c)
            prev_close = c
            continue

        # Dense entries
        filled_this_bar = 0
        for lv in buy_levels:
            if max_fills_per_bar > 0 and filled_this_bar >= max_fills_per_bar:
                break
            if prev_close > lv >= l:
                before = len(lots)
                open_lot(+1, lv, lv, box, hi, lo)
                if len(lots) > before:
                    filled_this_bar += 1
        for lv in sell_levels:
            if max_fills_per_bar > 0 and filled_this_bar >= max_fills_per_bar:
                break
            if prev_close < lv <= h:
                before = len(lots)
                open_lot(-1, lv, lv, box, hi, lo)
                if len(lots) > before:
                    filled_this_bar += 1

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

    return BoxDenseResult(
        params={
            "lookback": lookback,
            "max_width_pct": max_width_pct,
            "min_width_pct": min_width_pct,
            "step": step,
            "take_profit": take_profit,
            "lever": lever,
            "margin": margin,
            "fee_rate": fee_rate,
            "break_buffer_pct": break_buffer_pct,
            "max_atr_ratio": max_atr_ratio,
            "max_lots": max_lots,
            "bar_minutes": bar_minutes,
            "edge_frac": edge_frac,
            "slippage_pts": slippage_pts,
            "break_fee_rate": break_fee_rate if break_fee_rate is not None else fee_rate,
            "break_fill": break_fill,
            "max_fills_per_bar": max_fills_per_bar,
            "mode": "buy_below_mid_sell_above_mid",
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
        boxes_seen=len(boxes),
        boxes_traded=len(boxes_traded),
        fills=fills,
        hours=int((len(candles) - start_i) * bar_minutes / 60),
        sharpe_like=sharpe,
        calmar_like=ret_pct / max_dd if max_dd > 1e-6 else (ret_pct if ret_pct > 0 else 0.0),
        avg_hold_bars=(hold_bars_sum / trades) if trades else 0.0,
    )


def dense_ladder_plan(
    box: Box,
    step: float = 1.0,
    take_profit: float = 6.0,
    edge_frac: float = 0.5,
) -> dict[str, Any]:
    """For live/paper: buy near support / sell near resistance, TP=±take_profit, SL=box break."""
    levels = _levels(box.low, box.high, step)
    mid = box.mid
    ef = min(max(edge_frac, 0.15), 0.5)
    buy_ceil = box.low + box.width * ef
    sell_floor = box.high - box.width * ef
    buys = []
    sells = []
    for lv in levels:
        if lv <= buy_ceil + 1e-9 and lv < mid and lv + take_profit <= box.high + 1e-9:
            buys.append({"entry": lv, "tp": round(lv + take_profit, 1), "side": "buy"})
        if lv >= sell_floor - 1e-9 and lv > mid and lv - take_profit >= box.low - 1e-9:
            sells.append({"entry": lv, "tp": round(lv - take_profit, 1), "side": "sell"})
    return {
        "box": box.to_dict(),
        "step": step,
        "take_profit": take_profit,
        "edge_frac": ef,
        "n_levels": len(levels),
        "n_buy_orders": len(buys),
        "n_sell_orders": len(sells),
        "buys": buys,
        "sells": sells,
        "stop": {
            "break_up": round(box.high, 1),
            "break_down": round(box.low, 1),
            "action": "flatten_all",
        },
    }
