#!/usr/bin/env python3
"""Stress-test box-dense at 10X for liquidation risk on historical XAU data."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.box import scan_boxes  # noqa: E402
from okxuai.box_dense import _levels  # noqa: E402
from okxuai.history import load_or_fetch  # noqa: E402

RUNS = ROOT / "runs"


@dataclass
class Lot:
    side: int
    entry: float
    qty: float
    tp: float
    level: float


def run_liq_stress(
    candles: list[list[str]],
    *,
    margin: float = 300.0,
    lever: float = 10.0,
    lookback: int = 24,
    max_width_pct: float = 2.5,
    step: float = 1.0,
    take_profit: float = 6.0,
    max_lots: int = 10,
    max_atr_ratio: float = 0.95,
    fee_rate: float = 0.0002,
    ct_val: float = 0.001,
    break_buffer_pct: float = 0.02,
    mmr: float = 0.01,
) -> dict:
    """
    Same trading rules as box_dense, plus liquidation check each bar:
    equity_mark <= maint_margin_required  => liquidated.
    maint ≈ mmr * abs(net_notional) for simplified cross one-strategy account.
    """
    boxes = scan_boxes(
        candles,
        lookback=lookback,
        max_width_pct=max_width_pct,
        max_atr_ratio=max_atr_ratio,
        break_buffer_pct=break_buffer_pct,
    )
    bar_box = {}
    for b in boxes:
        for i in range(b.start_i, min(b.end_i, len(candles))):
            bar_box[i] = b

    equity = margin
    peak = margin
    max_dd = 0.0
    min_equity = margin
    min_equity_pct = 100.0
    max_one_way_notional = 0.0
    max_abs_net_contracts = 0.0
    max_lots_open = 0
    max_unrealized_loss = 0.0
    liquidated = False
    liq_bar = None
    liq_px = None
    liq_reason = ""
    near_liq_events = 0  # equity < 20% of margin
    tp_hits = sl_hits = trades = 0

    lots: list[Lot] = []
    occupied: set[float] = set()
    notional_budget = margin * lever
    start_i = lookback + 2
    prev_close = float(candles[start_i - 1][4])
    active_id = None
    buy_levels: list[float] = []
    sell_levels: list[float] = []

    def net_pos() -> float:
        return sum(l.side * l.qty for l in lots)

    def mtm(px: float) -> float:
        return sum(l.side * l.qty * ct_val * (px - l.entry) for l in lots)

    def one_way_notional(px: float) -> float:
        long_n = sum(l.qty * ct_val * px for l in lots if l.side > 0)
        short_n = sum(l.qty * ct_val * px for l in lots if l.side < 0)
        return max(long_n, short_n)

    def maint_req(px: float) -> float:
        return abs(net_pos()) * ct_val * px * mmr

    def close_lot(idx: int, px: float, reason: str) -> None:
        nonlocal equity, tp_hits, sl_hits, trades
        lot = lots.pop(idx)
        occupied.discard(lot.level)
        pnl = lot.side * lot.qty * ct_val * (px - lot.entry)
        fee = lot.qty * ct_val * px * fee_rate
        equity += pnl - fee
        trades += 1
        if reason == "tp":
            tp_hits += 1
        elif reason == "sl":
            sl_hits += 1

    def flatten(px: float, reason: str) -> None:
        while lots:
            close_lot(0, px, reason)

    def open_lot(side: int, px: float, level: float, box) -> None:
        nonlocal equity
        if len(lots) >= max_lots or level in occupied:
            return
        tp = px + take_profit if side > 0 else px - take_profit
        if side > 0 and tp > box.high + 1e-9:
            return
        if side < 0 and tp < box.low - 1e-9:
            return
        qty = max(1.0, (notional_budget / max_lots) / (px * ct_val))
        fee = qty * ct_val * px * fee_rate
        equity -= fee
        lots.append(Lot(side=side, entry=px, qty=qty, tp=tp, level=level))
        occupied.add(level)

    def check_liq(px: float, i: int, tag: str) -> bool:
        nonlocal liquidated, liq_bar, liq_px, liq_reason, near_liq_events
        nonlocal min_equity, min_equity_pct, max_dd, peak
        nonlocal max_one_way_notional, max_abs_net_contracts, max_lots_open, max_unrealized_loss
        u = mtm(px)
        eq = equity + u
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak > 0 else 0.0)
        min_equity = min(min_equity, eq)
        min_equity_pct = min(min_equity_pct, eq / margin * 100)
        max_one_way_notional = max(max_one_way_notional, one_way_notional(px))
        max_abs_net_contracts = max(max_abs_net_contracts, abs(net_pos()))
        max_lots_open = max(max_lots_open, len(lots))
        if u < 0:
            max_unrealized_loss = max(max_unrealized_loss, -u)
        if eq < margin * 0.2:
            near_liq_events += 1
        # simplified OKX-like: liquidate if mark equity <= maintenance requirement
        # or equity fully wiped
        req = maint_req(px)
        if eq <= req or eq <= 0:
            liquidated = True
            liq_bar = i
            liq_px = px
            liq_reason = tag
            return True
        return False

    for i in range(start_i, len(candles)):
        _o, h, l, c = map(float, candles[i][1:5])
        box = bar_box.get(i)

        # stress both bar extremes then close
        for px, tag in ((l, "bar_low"), (h, "bar_high"), (c, "bar_close")):
            if check_liq(px, i, tag):
                return _result(
                    margin, lever, equity, min_equity, min_equity_pct, max_dd,
                    max_one_way_notional, max_abs_net_contracts, max_lots_open,
                    max_unrealized_loss, liquidated, liq_bar, liq_px, liq_reason,
                    near_liq_events, tp_hits, sl_hits, trades, candles, i, mmr,
                    lookback, max_width_pct, step, take_profit, max_lots,
                )

        if box is None:
            if lots:
                flatten(c, "sl")
            prev_close = c
            active_id = None
            continue

        bid = (box.start_i, box.low, box.high)
        if bid != active_id:
            if lots:
                flatten(c, "sl")
            active_id = bid
            occupied.clear()
            all_lv = _levels(box.low, box.high, step)
            mid = box.mid
            buy_levels = [lv for lv in all_lv if lv < mid and lv + take_profit <= box.high + 1e-9]
            sell_levels = [lv for lv in all_lv if lv > mid and lv - take_profit >= box.low - 1e-9]

        pad = box.width * break_buffer_pct
        if h > box.high + pad or l < box.low - pad:
            # adverse wick first then flatten at close (worse case for liq)
            bad = l if l < box.low else h
            if check_liq(bad, i, "breakout_wick"):
                return _result(
                    margin, lever, equity, min_equity, min_equity_pct, max_dd,
                    max_one_way_notional, max_abs_net_contracts, max_lots_open,
                    max_unrealized_loss, liquidated, liq_bar, liq_px, liq_reason,
                    near_liq_events, tp_hits, sl_hits, trades, candles, i, mmr,
                    lookback, max_width_pct, step, take_profit, max_lots,
                )
            flatten(c, "sl")
            if check_liq(c, i, "after_break_flatten"):
                return _result(
                    margin, lever, equity, min_equity, min_equity_pct, max_dd,
                    max_one_way_notional, max_abs_net_contracts, max_lots_open,
                    max_unrealized_loss, liquidated, liq_bar, liq_px, liq_reason,
                    near_liq_events, tp_hits, sl_hits, trades, candles, i, mmr,
                    lookback, max_width_pct, step, take_profit, max_lots,
                )
            prev_close = c
            continue

        j = len(lots) - 1
        while j >= 0:
            lot = lots[j]
            if lot.side > 0 and h >= lot.tp:
                close_lot(j, lot.tp, "tp")
            elif lot.side < 0 and l <= lot.tp:
                close_lot(j, lot.tp, "tp")
            j -= 1

        for lv in buy_levels:
            if prev_close > lv >= l:
                open_lot(+1, lv, lv, box)
        for lv in sell_levels:
            if prev_close < lv <= h:
                open_lot(-1, lv, lv, box)

        if check_liq(c, i, "after_entries"):
            return _result(
                margin, lever, equity, min_equity, min_equity_pct, max_dd,
                max_one_way_notional, max_abs_net_contracts, max_lots_open,
                max_unrealized_loss, liquidated, liq_bar, liq_px, liq_reason,
                near_liq_events, tp_hits, sl_hits, trades, candles, i, mmr,
                lookback, max_width_pct, step, take_profit, max_lots,
            )
        prev_close = c

    if lots:
        flatten(float(candles[-1][4]), "sl")

    return _result(
        margin, lever, equity, min_equity, min_equity_pct, max_dd,
        max_one_way_notional, max_abs_net_contracts, max_lots_open,
        max_unrealized_loss, False, None, None, "",
        near_liq_events, tp_hits, sl_hits, trades, candles, len(candles) - 1, mmr,
        lookback, max_width_pct, step, take_profit, max_lots,
    )


def _result(
    margin, lever, equity, min_equity, min_equity_pct, max_dd,
    max_one_way_notional, max_abs_net_contracts, max_lots_open,
    max_unrealized_loss, liquidated, liq_bar, liq_px, liq_reason,
    near_liq_events, tp_hits, sl_hits, trades, candles, i, mmr,
    lookback, max_width_pct, step, take_profit, max_lots,
) -> dict:
    return {
        "margin": margin,
        "lever": lever,
        "mmr": mmr,
        "liquidated": liquidated,
        "liq_bar": liq_bar,
        "liq_ts": candles[liq_bar][0] if liquidated and liq_bar is not None else None,
        "liq_px": liq_px,
        "liq_reason": liq_reason,
        "end_equity": round(equity, 2),
        "ret_pct": round((equity - margin) / margin * 100, 2),
        "min_equity": round(min_equity, 2),
        "min_equity_pct_of_margin": round(min_equity_pct, 2),
        "max_dd_pct": round(max_dd, 2),
        "max_unrealized_loss": round(max_unrealized_loss, 2),
        "max_one_way_notional": round(max_one_way_notional, 2),
        "max_abs_net_contracts": round(max_abs_net_contracts, 2),
        "max_lots_open": max_lots_open,
        "near_liq_bar_events_eq_lt_20pct_margin": near_liq_events,
        "tp_hits": tp_hits,
        "sl_hits": sl_hits,
        "trades": trades,
        "params": {
            "lookback": lookback,
            "max_width_pct": max_width_pct,
            "step": step,
            "take_profit": take_profit,
            "max_lots": max_lots,
            "lever": lever,
            "margin": margin,
        },
    }


def slice_months(candles, months: float):
    end = int(candles[-1][0])
    start = end - int(months * 30 * 24 * 3600 * 1000)
    return [c for c in candles if int(c[0]) >= start]


def main():
    candles = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    margin = 300.0
    configs = [
        # recommend @10x
        {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95},
        {"lookback": 24, "max_width_pct": 3.0, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95},
        {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 20, "max_atr_ratio": 0.95},
        {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 40, "max_atr_ratio": 0.95},
        {"lookback": 48, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.85},
        {"lookback": 24, "max_width_pct": 2.5, "step": 2.0, "max_lots": 10, "max_atr_ratio": 0.95},
        {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95, "break_buffer_pct": 0.0},
    ]
    windows = [1, 3, 6, 12]
    mmrs = [0.005, 0.01, 0.02]

    rows = []
    for cfg in configs:
        for months in windows:
            for mmr in mmrs:
                sliced = slice_months(candles, months)
                kwargs = dict(cfg)
                br = kwargs.pop("break_buffer_pct", 0.02)
                r = run_liq_stress(
                    sliced,
                    margin=margin,
                    lever=10.0,
                    take_profit=6.0,
                    mmr=mmr,
                    break_buffer_pct=br,
                    **kwargs,
                )
                r["window"] = f"{months}m"
                r["break_buffer_pct"] = br
                rows.append(r)
                flag = "LIQ" if r["liquidated"] else "OK"
                print(
                    f"{flag} w={months}m mmr={mmr} lots={cfg.get('max_lots')} "
                    f"step={cfg.get('step')} buf={br} "
                    f"minEq={r['min_equity']:.1f}({r['min_equity_pct_of_margin']:.1f}%) "
                    f"dd={r['max_dd_pct']:.1f}% maxOW={r['max_one_way_notional']:.0f} "
                    f"ret={r['ret_pct']:.1f}%"
                )

    liqs = [r for r in rows if r["liquidated"]]
    worst = sorted(rows, key=lambda r: r["min_equity_pct_of_margin"])[:15]
    summary = {
        "margin": margin,
        "lever": 10,
        "n_tests": len(rows),
        "n_liquidated": len(liqs),
        "liquidated_cases": liqs,
        "worst_min_equity": worst,
        "note": (
            "Simplified cross-margin liq: equity_mark <= mmr*|net_notional| or equity<=0. "
            "Checks bar high/low/close. Historical 1H; gaps inside bar not fully modeled."
        ),
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / "liq_stress_10x_300u.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("==== SUMMARY ====")
    print(f"tests={len(rows)} liquidated={len(liqs)}")
    print(f"wrote {out}")
    if not liqs:
        w = worst[0]
        print(
            f"no liq in sample; worst min equity={w['min_equity']}U "
            f"({w['min_equity_pct_of_margin']}% of margin) dd={w['max_dd_pct']}% "
            f"window={w['window']} lots={w['params']['max_lots']}"
        )


if __name__ == "__main__":
    main()
