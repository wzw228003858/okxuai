"""Neutral contract-grid backtester for XAU-USDT-SWAP."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class BacktestResult:
    params: dict[str, Any]
    window: str
    start_ts: int
    end_ts: int
    equity0: float
    equity1: float
    ret_pct: float
    max_dd_pct: float
    sharpe_like: float
    grid_pnl: float
    fee_paid: float
    funding_paid: float
    mtm_pnl: float
    fills: int
    breakouts: int
    hours: int
    calmar_like: float
    bars: int = 0

    def score(self) -> float:
        """Higher is better: return penalized by drawdown."""
        dd = max(self.max_dd_pct, 0.01)
        return self.ret_pct / dd


def _levels(min_px: float, max_px: float, grid_num: int) -> list[float]:
    step = (max_px - min_px) / grid_num
    return [min_px + step * i for i in range(grid_num + 1)]


def _range_from_lookback(
    candles: list[list[str]],
    i: int,
    lookback_bars: int,
    range_band: float,
) -> tuple[float, float]:
    start = max(0, i - lookback_bars)
    window = candles[start:i]
    if len(window) < 2:
        window = candles[max(0, i - 1) : i + 1]
    hi = max(float(c[2]) for c in window)
    lo = min(float(c[3]) for c in window)
    mid = (hi + lo) / 2.0
    half = (hi - lo) / 2.0 * range_band
    return mid - half, mid + half


def run_neutral_grid(
    candles: list[list[str]],
    *,
    lookback_bars: int = 24 * 7,
    range_band: float = 0.9,
    grid_num: int = 20,
    lever: float = 2.0,
    margin: float = 100.0,
    sl_ratio: float = 0.1,
    maker_fee: float = 0.0002,
    taker_fee: float = 0.0005,
    funding_per_8h: float = 0.00005,
    ct_val: float = 0.001,
    rebalance_bars: int = 24 * 7,
    use_maker: bool = True,
    bar_minutes: int = 60,
) -> BacktestResult:
    """
    Approximate OKX neutral contract grid on any bar size.
    bar_minutes: 60 for 1H, 1 for 1m (funding / sharpe scaling).
    """
    if len(candles) < lookback_bars + 10:
        raise ValueError("not enough candles")

    fee_rate = maker_fee if use_maker else taker_fee
    peak = margin
    max_dd = 0.0
    grid_pnl = 0.0
    fee_paid = 0.0
    funding_paid = 0.0
    fills = 0
    breakouts = 0
    pos_contracts = 0.0
    avg_entry = 0.0
    equity_series: list[float] = []

    bars_per_8h = max(1, int(8 * 60 / bar_minutes))
    bars_per_year = max(1, int(365 * 24 * 60 / bar_minutes))

    min_px, max_px = _range_from_lookback(candles, lookback_bars, lookback_bars, range_band)
    levels = _levels(min_px, max_px, grid_num)
    last_rebalance = lookback_bars
    paused_until = -1

    mid0 = (min_px + max_px) / 2.0
    notional = margin * lever
    max_contracts = max(1.0, notional / (mid0 * ct_val))
    contracts_per_grid = max(1.0, max_contracts / max(grid_num / 2.0, 1.0))

    start_i = lookback_bars
    prev_close = float(candles[start_i - 1][4])

    for i in range(start_i, len(candles)):
        _o, h, l, c = map(float, candles[i][1:5])

        if i % bars_per_8h == 0 and pos_contracts != 0:
            fund = abs(pos_contracts) * ct_val * c * funding_per_8h
            signed = fund if pos_contracts > 0 else -fund * 0.5
            funding_paid += signed

        if i - last_rebalance >= rebalance_bars or i == start_i:
            min_px, max_px = _range_from_lookback(candles, i, lookback_bars, range_band)
            pad = (max_px - min_px) * 0.02
            if c <= min_px:
                min_px = c - pad
            if c >= max_px:
                max_px = c + pad
            levels = _levels(min_px, max_px, grid_num)
            last_rebalance = i
            paused_until = -1
            mid0 = (min_px + max_px) / 2.0
            max_contracts = max(1.0, notional / (mid0 * ct_val))
            contracts_per_grid = max(1.0, max_contracts / max(grid_num / 2.0, 1.0))

        mtm = pos_contracts * ct_val * (c - avg_entry) if pos_contracts != 0 else 0.0
        equity = margin + grid_pnl - fee_paid - funding_paid + mtm
        peak = max(peak, equity)
        dd = (peak - equity) / peak * 100 if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
        equity_series.append(equity)

        if i < paused_until:
            prev_close = c
            continue

        if margin > 0 and mtm < -sl_ratio * margin:
            if pos_contracts != 0:
                fee = abs(pos_contracts) * ct_val * c * taker_fee
                fee_paid += fee
                grid_pnl += mtm
                pos_contracts = 0.0
                avg_entry = 0.0
                breakouts += 1
                paused_until = i + max(rebalance_bars // 2, 1)
            prev_close = c
            continue

        if c < min_px or c > max_px:
            breakouts += 1
            prev_close = c
            continue

        path_low, path_high = l, h
        # only levels inside bar range (speed for 1m)
        for lv in levels:
            if lv < min(prev_close, path_low) - 1e-9 or lv > max(prev_close, path_high) + 1e-9:
                # still allow cross detection via prev vs path
                pass
            if prev_close > lv >= path_low and pos_contracts < max_contracts:
                qty = contracts_per_grid
                px = lv
                fee_paid += qty * ct_val * px * fee_rate
                new_pos = pos_contracts + qty
                if new_pos != 0:
                    avg_entry = (
                        (avg_entry * pos_contracts + px * qty) / new_pos if pos_contracts != 0 else px
                    )
                pos_contracts = new_pos
                fills += 1
            if prev_close < lv <= path_high and pos_contracts > -max_contracts:
                qty = contracts_per_grid
                px = lv
                fee_paid += qty * ct_val * px * fee_rate
                if pos_contracts > 0:
                    close_qty = min(pos_contracts, qty)
                    grid_pnl += close_qty * ct_val * (px - avg_entry)
                    pos_contracts -= close_qty
                    if pos_contracts <= 1e-12:
                        pos_contracts = 0.0
                        avg_entry = 0.0
                    rem = qty - close_qty
                    if rem > 0:
                        avg_entry = px
                        pos_contracts = -rem
                else:
                    new_pos = pos_contracts - qty
                    if pos_contracts == 0:
                        avg_entry = px
                        pos_contracts = -qty
                    else:
                        avg_entry = (avg_entry * abs(pos_contracts) + px * qty) / abs(new_pos)
                        pos_contracts = new_pos
                fills += 1

        prev_close = c

    last = float(candles[-1][4])
    mtm_final = pos_contracts * ct_val * (last - avg_entry) if pos_contracts != 0 else 0.0
    equity1 = margin + grid_pnl - fee_paid - funding_paid + mtm_final
    ret_pct = (equity1 - margin) / margin * 100 if margin else 0.0

    rets = []
    for a, b in zip(equity_series, equity_series[1:]):
        if a > 0:
            rets.append((b - a) / a)
    if len(rets) > 2:
        mean = sum(rets) / len(rets)
        var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
        std = var**0.5
        sharpe = (mean / std) * (bars_per_year**0.5) if std > 1e-12 else 0.0
    else:
        sharpe = 0.0

    calmar = ret_pct / max_dd if max_dd > 1e-6 else (ret_pct if ret_pct > 0 else 0.0)
    n_bars = len(candles) - start_i

    return BacktestResult(
        params={
            "lookback_bars": lookback_bars,
            "range_band": range_band,
            "grid_num": grid_num,
            "lever": lever,
            "margin": margin,
            "sl_ratio": sl_ratio,
            "rebalance_bars": rebalance_bars,
            "fee_rate": fee_rate,
            "bar_minutes": bar_minutes,
        },
        window="",
        start_ts=int(candles[start_i][0]),
        end_ts=int(candles[-1][0]),
        equity0=margin,
        equity1=equity1,
        ret_pct=ret_pct,
        max_dd_pct=max_dd,
        sharpe_like=sharpe,
        grid_pnl=grid_pnl,
        fee_paid=fee_paid,
        funding_paid=funding_paid,
        mtm_pnl=mtm_final,
        fills=fills,
        breakouts=breakouts,
        hours=int(n_bars * bar_minutes / 60),
        calmar_like=calmar,
        bars=n_bars,
    )


def slice_last_months(candles: list[list[str]], months: float) -> list[list[str]]:
    if not candles:
        return []
    end = int(candles[-1][0])
    start = end - int(months * 30 * 24 * 3600 * 1000)
    return [c for c in candles if int(c[0]) >= start]
