"""Walk-forward structure backtest with per-kind PnL ledger."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from .strategies import StrategyRouter
from .strategies.base import OrderIntent
from .structure import StructureKind, StructureState, risk_for
from .structure_detect import update_structure
from .structure_handover import decide_handover


@dataclass
class Lot:
    side: int
    entry: float
    qty: float
    tp: float
    kind: str
    tag: str
    open_i: int
    curve: str = ""  # mild|steep|"" for channel fills


@dataclass
class KindLedger:
    kind: str
    pnl: float = 0.0
    fees: float = 0.0
    trades: int = 0
    wins: int = 0
    fills: int = 0
    tp_hits: int = 0
    sl_hits: int = 0
    bars_active: int = 0
    orders_posted: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        return d


def _ledger_key(kind: str, curve: str = "") -> str:
    if curve and kind.startswith("channel_"):
        return f"{kind}_{curve}"
    return kind


@dataclass
class StructureBacktestResult:
    params: dict[str, Any]
    equity0: float
    equity1: float
    ret_pct: float
    max_dd_pct: float
    trades: int
    wins: int
    fee_paid: float
    fills: int
    hours: int
    by_kind: dict[str, dict[str, Any]] = field(default_factory=dict)
    sharpe_like: float = 0.0

    def score(self) -> float:
        return self.ret_pct / max(self.max_dd_pct, 0.01)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.score()
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        return d


def _kind_or_mid(kind: str) -> StructureKind:
    try:
        return StructureKind(kind)
    except ValueError:
        return StructureKind.DENSE_MID


def _qty(notional: float, max_lots: int, px: float, ct_val: float) -> float:
    lots = max(int(max_lots), 1)
    return max(1.0, (notional / lots) / (px * ct_val))


def run_structure_backtest(
    candles: list[list[str]],
    *,
    risk_overrides: Optional[dict[str, dict[str, Any]]] = None,
    margin: float = 300.0,
    lever: float = 20.0,
    fee_rate: float = 0.0002,
    break_fee_rate: float = 0.0005,
    ct_val: float = 0.001,
    slippage_pts: float = 0.1,
    start_i: int = 80,
    step_detect: int = 1,
    use_15m_assist: bool = False,
    break_confirm_bars: int = 1,
    use_dxy_bias: bool = True,
    use_news_halt: bool = True,
    eur_candles: Optional[list[list[str]]] = None,
) -> StructureBacktestResult:
    """
    Bar loop: update_structure → StrategyRouter.plan → limit fills / TP / break flatten.
    Pending intents tracked by tag; max concurrent lots limited by kind risk.max_lots.
    Gates (session / DXY / news / retest) applied per bar when enabled.
    """
    from .structure_gates import gate_from_history

    ov = risk_overrides or {}
    router = StrategyRouter(ov)
    st = StructureState(kind=StructureKind.TRANSITION, use_15m_assist=use_15m_assist)

    equity = float(margin)
    peak = float(margin)
    max_dd = 0.0
    fee_paid = 0.0
    trades = 0
    wins = 0
    fills = 0
    lots: list[Lot] = []
    pending: dict[str, OrderIntent] = {}  # tag → intent
    active_kind = StructureKind.TRANSITION
    ledgers: dict[str, KindLedger] = {}
    equity_series: list[float] = []
    notional = margin * lever
    gate_halts = 0
    dxy_blocks = 0

    def ledger(k: str) -> KindLedger:
        if k not in ledgers:
            ledgers[k] = KindLedger(kind=k)
        return ledgers[k]

    def mtm(px: float) -> float:
        return sum(lot.side * lot.qty * ct_val * (px - lot.entry) for lot in lots)

    def close_lot(idx: int, px: float, reason: str) -> None:
        nonlocal equity, fee_paid, trades, wins, fills
        lot = lots.pop(idx)
        pnl = lot.side * lot.qty * ct_val * (px - lot.entry)
        fr = fee_rate if reason == "tp" else break_fee_rate
        fee = lot.qty * ct_val * px * fr
        fee_paid += fee
        equity += pnl - fee
        trades += 1
        fills += 1
        lg = ledger(_ledger_key(lot.kind, lot.curve))
        lg.pnl += pnl - fee
        lg.fees += fee
        lg.trades += 1
        lg.fills += 1
        if pnl - fee > 0:
            wins += 1
            lg.wins += 1
        if reason == "tp":
            lg.tp_hits += 1
        else:
            lg.sl_hits += 1

    def flatten_all(px: float, reason: str = "sl") -> None:
        while lots:
            close_lot(0, px, reason)

    def kind_open_count(kind: str) -> int:
        return sum(1 for x in lots if x.kind == kind)

    def try_fill(intent: OrderIntent, kind: str, hi: float, lo: float, c: float, i: int, curve: str = "") -> bool:
        nonlocal fills, fee_paid, equity
        band = curve or ""
        risk = risk_for(_kind_or_mid(kind), ov.get(kind))
        if kind.startswith("channel_") and isinstance(ov.get(kind), dict):
            from .structure import resolve_channel_risk

            tmp = StructureState(
                kind=_kind_or_mid(kind),
                slope_low=st.slope_low,
                slope_high=st.slope_high,
                pred_low=st.pred_low,
                pred_high=st.pred_high,
            )
            risk, band = resolve_channel_risk(_kind_or_mid(kind), ov.get(kind), tmp)
        if int(risk.max_lots) <= 0:
            return False
        if kind_open_count(kind) >= int(risk.max_lots):
            return False
        if any(x.tag == intent.tag for x in lots):
            return False
        side = 1 if intent.side == "buy" else -1
        touched = (side > 0 and lo <= intent.px + 1e-9) or (side < 0 and hi >= intent.px - 1e-9)
        if not touched:
            return False
        if side > 0 and c > intent.px + max(risk.take_profit, 8):
            return False
        if side < 0 and c < intent.px - max(risk.take_profit, 8):
            return False
        fill_px = intent.px + slippage_pts if side > 0 else intent.px - slippage_pts
        tp = intent.tp
        qty = _qty(notional, max(int(risk.max_lots), 1), fill_px, ct_val) * max(int(intent.sz_lots), 1)
        fee = qty * ct_val * fill_px * fee_rate
        fee_paid += fee
        equity -= fee
        lots.append(
            Lot(
                side=side,
                entry=fill_px,
                qty=qty,
                tp=tp,
                kind=kind,
                tag=intent.tag,
                open_i=i,
                curve=band,
            )
        )
        fills += 1
        lg = ledger(_ledger_key(kind, band))
        lg.fills += 1
        lg.fees += fee
        pending.pop(intent.tag, None)
        return True

    n = len(candles)
    for i in range(start_i, n, step_detect):
        window = candles[: i + 1]
        try:
            bar_ts = int(float(candles[i][0])) / 1000.0
        except Exception:
            bar_ts = 0.0
        gate = gate_from_history(
            ts=bar_ts,
            eur_candles=eur_candles,
            use_dxy=use_dxy_bias,
            use_news=use_news_halt,
        )
        if gate.news_halt:
            gate_halts += 1
        prev_st = StructureState.from_dict(st.to_dict())
        st = update_structure(
            st,
            window,
            break_confirm_bars=break_confirm_bars,
            gate=gate,
            news_halt=gate.news_halt,
        )
        o, h, l, c = map(float, candles[i][1:5])

        eq_mark = equity + mtm(c)
        peak = max(peak, eq_mark)
        max_dd = max(max_dd, (peak - eq_mark) / peak * 100 if peak > 0 else 0.0)
        equity_series.append(eq_mark)

        # TP checks
        j = 0
        while j < len(lots):
            lot = lots[j]
            hit = (lot.side > 0 and h >= lot.tp) or (lot.side < 0 and l <= lot.tp)
            if hit:
                close_lot(j, lot.tp, "tp")
            else:
                j += 1

        plan = router.plan(st, last=c)
        if (
            plan.action == "idle"
            and "dxy_bias" in plan.detail
            and not any(k in plan.detail for k in ("await_retest", "news_halt", "disabled", "soft_skip"))
        ):
            dxy_blocks += 1
        kind_s = st.kind.value
        curve = str(plan.detail.get("curve") or "")

        # structure / channel switch: refine overlap (cancel old; flatten only when needed)
        positions = [
            {
                "pos": float(lot.qty if lot.side > 0 else -lot.qty),
                "posSide": "long" if lot.side > 0 else "short",
            }
            for lot in lots
        ]
        ho = decide_handover(prev_st, st, last=c, positions=positions)
        if ho.mode != "none":
            for pfx in ho.cancel_prefixes:
                if pfx:
                    pending = {t: o for t, o in pending.items() if not t.startswith(pfx)}
            if ho.flatten:
                if lots:
                    flatten_all(c, "sl")
            elif ho.mode == "nested":
                for lot in lots:
                    if lot.kind == prev_st.kind.value:
                        lot.kind = kind_s
            plan.flatten = plan.flatten or ho.flatten
            plan.continue_place = bool(ho.continue_place)
            plan.detail = dict(plan.detail or {})
            plan.detail["handover"] = ho.to_dict()

        # leave market: transition / news / broken / exit handover
        leave = (
            st.kind == StructureKind.TRANSITION
            or st.broken
            or st.news_halt
            or ho.mode == "exit"
        )
        if leave:
            if lots:
                flatten_all(c, "sl")
            pending.clear()
            active_kind = st.kind
            continue

        # peer/nested replace may flatten then still place same bar
        if plan.flatten and not plan.continue_place:
            if lots:
                flatten_all(c, "sl")
            pending.clear()
            active_kind = st.kind
            continue

        active_kind = st.kind

        if st.kind.is_tradable:
            ledger(_ledger_key(kind_s, curve)).bars_active += 1

        # refresh pending from plan (replace same-kind tags)
        if (plan.action in ("place", "hold") or plan.continue_place) and plan.orders:
            keep_tags = {o.tag for o in plan.orders}
            pref = st.kind.order_prefix
            pending = {
                t: o
                for t, o in pending.items()
                if t in keep_tags or not t.startswith(pref)
            }
            for o in plan.orders:
                pending[o.tag] = o
                ledger(_ledger_key(kind_s, curve)).orders_posted += 1

        # pierce rails while still in structure → flatten this kind
        if st.kind.is_tradable:
            pad = max(st.width() * 0.02, 0.5)
            brk = h > st.pred_high + pad or l < st.pred_low - pad
            if brk and lots:
                k = 0
                while k < len(lots):
                    if lots[k].kind == kind_s:
                        px = c - slippage_pts if lots[k].side > 0 else c + slippage_pts
                        close_lot(k, px, "sl")
                    else:
                        k += 1
                pending = {t: o for t, o in pending.items() if not t.startswith(st.kind.order_prefix)}

        # try fills on pending (cap 2 new fills / bar)
        filled_now = 0
        for tag, intent in list(pending.items()):
            if filled_now >= 2:
                break
            if tag.startswith("xw"):
                knd = "dense_wide"
            elif tag.startswith("xm"):
                knd = "dense_mid"
            elif tag.startswith("xt"):
                knd = "dense_tight"
            elif tag.startswith("cu"):
                knd = "channel_up"
            elif tag.startswith("cd"):
                knd = "channel_down"
            else:
                knd = kind_s
            if try_fill(intent, knd, h, l, c, i, curve=curve if knd == kind_s else ""):
                filled_now += 1

        active_kind = st.kind

    # EOD flatten
    if lots and candles:
        flatten_all(float(candles[-1][4]), "sl")

    # sharpe-like on equity diffs
    rets = []
    for a, b in zip(equity_series, equity_series[1:]):
        if a > 0:
            rets.append((b - a) / a)
    sharpe = 0.0
    if len(rets) > 10:
        mu = sum(rets) / len(rets)
        var = sum((x - mu) ** 2 for x in rets) / len(rets)
        sharpe = (mu / (var ** 0.5 + 1e-12)) * (len(rets) ** 0.5)

    hours = max(0, n - start_i)
    return StructureBacktestResult(
        params={
            "margin": margin,
            "lever": lever,
            "risk_overrides": ov,
            "fee_rate": fee_rate,
            "start_i": start_i,
            "break_confirm_bars": break_confirm_bars,
            "use_dxy_bias": use_dxy_bias,
            "use_news_halt": use_news_halt,
            "eur_bars": len(eur_candles or []),
            "gate_halts": gate_halts,
            "dxy_blocks": dxy_blocks,
        },
        equity0=float(margin),
        equity1=float(equity),
        ret_pct=(equity / margin - 1.0) * 100.0,
        max_dd_pct=float(max_dd),
        trades=trades,
        wins=wins,
        fee_paid=fee_paid,
        fills=fills,
        hours=hours,
        by_kind={k: v.to_dict() for k, v in ledgers.items()},
        sharpe_like=float(sharpe),
    )


def baseline_overrides() -> dict[str, dict[str, Any]]:
    """Uniform params (pre-diff) for comparison on same engine."""
    return {
        "dense_wide": {
            "max_lots": 3,
            "step": 1.0,
            "take_profit": 10.0,
            "edge_frac": 0.35,
            "trade_soft_dense": False,
        },
        "dense_mid": {
            "max_lots": 3,
            "step": 1.0,
            "take_profit": 10.0,
            "edge_frac": 0.35,
            "trade_soft_dense": False,
        },
        "dense_tight": {
            "max_lots": 3,
            "step": 1.0,
            "take_profit": 10.0,
            "edge_frac": 0.35,
            "trade_soft_dense": False,
        },
        "channel_up": {
            "max_lots": 1,
            "edge_frac": 0.25,
            "tp_frac": 0.55,
            "take_profit": 10.0,
            "trade_soft_dense": False,
        },
        "channel_down": {
            "max_lots": 1,
            "edge_frac": 0.25,
            "tp_frac": 0.55,
            "take_profit": 10.0,
            "trade_soft_dense": False,
        },
    }


def default_diff_overrides() -> dict[str, dict[str, Any]]:
    """Tuned toward per-kind ledger winners (channel_up / tight); cut losers' size."""
    return {
        "dense_wide": {
            "max_lots": 1,
            "step": 3.0,
            "take_profit": 16.0,
            "edge_frac": 0.25,
            "trade_soft_dense": False,
        },
        "dense_mid": {
            "max_lots": 1,
            "step": 1.0,
            "take_profit": 10.0,
            "edge_frac": 0.30,
            "trade_soft_dense": False,
        },
        "dense_tight": {
            "max_lots": 2,
            "step": 1.0,
            "take_profit": 5.0,
            "edge_frac": 0.20,
            "trade_soft_dense": False,
        },
        "channel_up": {
            "max_lots": 2,
            "edge_frac": 0.25,
            "tp_frac": 0.70,
            "take_profit": 14.0,
            "trade_soft_dense": False,
        },
        "channel_down": {
            "max_lots": 1,
            "edge_frac": 0.22,
            "tp_frac": 0.55,
            "take_profit": 10.0,
            "trade_soft_dense": False,
        },
    }
