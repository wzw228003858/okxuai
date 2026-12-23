"""Asia session range → London/NY breakout for XAU (UTC hours).

Build high/low during Asia window; after London open, trade confirmed
close breaks with stop at Asia mid (or opposite rail) and TP = R-multiple
or trail. Designed as a complement to dense box friction — not a replacement.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class AsiaOrbResult:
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
    sessions: int
    traded_sessions: int
    fills: int
    hours: int
    sharpe_like: float = 0.0
    score: float = 0.0
    win_rate: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.ret_pct / max(self.max_dd_pct, 0.01)
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        self.score = d["score"]
        self.win_rate = d["win_rate"]
        return d


def _utc_hour(ts_ms: int) -> tuple[int, int, int]:
    """Return (ymd_key as YYYYMMDD int, hour, weekday Mon=0)."""
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    ymd = dt.year * 10000 + dt.month * 100 + dt.day
    return ymd, dt.hour, dt.weekday()


@dataclass
class _Pos:
    side: int
    entry: float
    qty: float
    tp: float
    sl: float
    day: int


def run_asia_orb(
    candles: list[list[str]],
    *,
    asia_start_h: int = 0,  # UTC inclusive
    asia_end_h: int = 7,  # UTC exclusive — range built [start, end)
    trade_start_h: int = 7,  # London
    trade_end_h: int = 20,  # stop new entries (NY afternoon)
    min_range: float = 8.0,
    max_range: float = 45.0,
    break_buffer: float = 0.5,  # pts beyond Asia H/L
    tp_r: float = 1.2,  # reward : risk vs stop distance
    sl_at: str = "mid",  # mid | opposite
    one_trade_per_day: bool = True,
    confirm_close: bool = True,  # require close beyond break
    skip_weekend_gap: bool = True,
    risk_frac: float = 0.01,  # fraction of margin risked to stop distance
    qty_scale: float = 1.0,  # extra scaler on risk-based size
    lever: float = 20.0,
    margin: float = 300.0,
    fee_rate: float = 0.0002,
    break_fee_rate: float = 0.0005,
    ct_val: float = 0.001,
    slippage_pts: float = 0.2,
    bar_minutes: int = 60,
) -> AsiaOrbResult:
    equity = margin
    peak = margin
    max_dd = 0.0
    fee_paid = 0.0
    trades = wins = fills = tp_hits = sl_hits = 0
    sessions = traded_sessions = 0
    equity_series: list[float] = []
    pos: Optional[_Pos] = None

    # day state
    cur_day = -1
    asia_hi = -1e18
    asia_lo = 1e18
    asia_ready = False
    day_traded = False
    day_dir = 0  # locked breakout direction attempt

    def qty_for_risk(px: float, stop_dist: float) -> float:
        """Size so stop loss ≈ risk_frac * margin (in USDT)."""
        dist = max(stop_dist, 0.5)
        risk_usdt = margin * risk_frac * qty_scale
        # pnl per contract per point = ct_val
        raw = risk_usdt / (dist * ct_val) if ct_val > 0 else 1.0
        # also cap by lever notional
        notional_cap = margin * lever
        cap = notional_cap / (px * ct_val) if px > 0 and ct_val > 0 else raw
        return max(1.0, min(raw, cap))

    def close_pos(px: float, reason: str) -> None:
        nonlocal equity, fee_paid, trades, wins, fills, tp_hits, sl_hits, pos
        assert pos is not None
        fr = break_fee_rate if reason == "sl" else fee_rate
        pnl = pos.side * pos.qty * ct_val * (px - pos.entry)
        fee = pos.qty * ct_val * px * fr
        fee_paid += fee
        equity += pnl - fee
        trades += 1
        fills += 1
        if pnl - fee > 0:
            wins += 1
        if reason == "tp":
            tp_hits += 1
        else:
            sl_hits += 1
        pos = None

    def open_pos(side: int, px: float, sl: float, tp: float, day: int) -> None:
        nonlocal equity, fee_paid, fills, pos, day_traded, traded_sessions
        fill = px + slippage_pts if side > 0 else px - slippage_pts
        stop_dist = abs(fill - sl)
        q = qty_for_risk(fill, stop_dist)
        fee = q * ct_val * fill * fee_rate
        fee_paid += fee
        equity -= fee
        pos = _Pos(side=side, entry=fill, qty=q, tp=tp, sl=sl, day=day)
        fills += 1
        if not day_traded:
            traded_sessions += 1
        day_traded = True

    for i in range(len(candles)):
        ts = int(float(candles[i][0]))
        _o, h, l, c = map(float, candles[i][1:5])
        ymd, hour, wday = _utc_hour(ts)

        eq_mark = equity
        if pos is not None:
            eq_mark += pos.side * pos.qty * ct_val * (c - pos.entry)
        peak = max(peak, eq_mark)
        max_dd = max(max_dd, (peak - eq_mark) / peak * 100 if peak > 0 else 0.0)
        equity_series.append(eq_mark)

        # new UTC day
        if ymd != cur_day:
            if pos is not None:
                close_pos(c, "sl")
            cur_day = ymd
            asia_hi, asia_lo = -1e18, 1e18
            asia_ready = False
            day_traded = False
            day_dir = 0
            sessions += 1

        # manage open
        if pos is not None:
            if pos.side > 0:
                if h >= pos.tp:
                    close_pos(pos.tp, "tp")
                elif l <= pos.sl:
                    close_pos(pos.sl - slippage_pts, "sl")
            else:
                if l <= pos.tp:
                    close_pos(pos.tp, "tp")
                elif h >= pos.sl:
                    close_pos(pos.sl + slippage_pts, "sl")

        # build Asia range
        if asia_start_h <= hour < asia_end_h:
            asia_hi = max(asia_hi, h)
            asia_lo = min(asia_lo, l)
            continue

        # mark ready after Asia window once we have range
        if hour >= asia_end_h and not asia_ready and asia_hi > asia_lo:
            width = asia_hi - asia_lo
            if min_range <= width <= max_range:
                asia_ready = True
            else:
                asia_ready = False  # invalid — no trade today

        if not asia_ready or pos is not None:
            continue
        if one_trade_per_day and day_traded:
            continue
        if not (trade_start_h <= hour < trade_end_h):
            continue
        if skip_weekend_gap and wday == 0 and hour < trade_start_h + 2:
            # cautious Monday open
            pass

        width = asia_hi - asia_lo
        mid = (asia_hi + asia_lo) / 2.0
        up_lvl = asia_hi + break_buffer
        dn_lvl = asia_lo - break_buffer

        broke_up = (c > up_lvl) if confirm_close else (h > up_lvl)
        broke_dn = (c < dn_lvl) if confirm_close else (l < dn_lvl)
        if broke_up and broke_dn:
            continue
        if broke_up and day_dir <= 0:
            sl = mid if sl_at == "mid" else asia_lo - break_buffer
            risk = max(up_lvl - sl, 1.0)
            tp = up_lvl + risk * tp_r
            open_pos(+1, max(c, up_lvl), sl, tp, ymd)
            day_dir = +1
        elif broke_dn and day_dir >= 0:
            sl = mid if sl_at == "mid" else asia_hi + break_buffer
            risk = max(sl - dn_lvl, 1.0)
            tp = dn_lvl - risk * tp_r
            open_pos(-1, min(c, dn_lvl), sl, tp, ymd)
            day_dir = -1

    if pos is not None:
        close_pos(float(candles[-1][4]), "sl")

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

    res = AsiaOrbResult(
        params={
            "strategy": "asia_orb",
            "asia_start_h": asia_start_h,
            "asia_end_h": asia_end_h,
            "trade_start_h": trade_start_h,
            "trade_end_h": trade_end_h,
            "tp_r": tp_r,
            "sl_at": sl_at,
            "min_range": min_range,
            "max_range": max_range,
            "confirm_close": confirm_close,
            "risk_frac": risk_frac,
            "qty_scale": qty_scale,
            "lever": lever,
            "margin": margin,
            "slippage_pts": slippage_pts,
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
        sessions=sessions,
        traded_sessions=traded_sessions,
        fills=fills,
        hours=int(len(candles) * bar_minutes / 60),
        sharpe_like=sharpe,
    )
    res.to_dict()
    return res
