"""Event-driven mopi v3.3 backtest engine."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional

from okxuai.history import load_stored_candles

from .atr import atr_pct, f2a_for_grade, grade_atr_pct
from .candles_util import (
    aggregate_4h_from_1h,
    close_24h_ago,
    end_i_closed_before,
    iter_place_times,
    price_at_decision,
    slice_candles_window,
)
from .intrabar import AbsIntraResolver
from .ladders import LadderOrder, build_ladders
from .params import MopiParams, load_params
from .swings import bias_1h, build_4h_anchor


@dataclass
class WorkingOrder:
    order: LadderOrder
    placed_ts: int
    expire_ts: int


@dataclass
class Position:
    order: LadderOrder
    entry_ts: int
    entry_px: float
    notional: float
    remain_frac: float = 1.0
    t1_done: bool = False
    equity_at_entry: float = 0.0
    active_sl: float = 0.0  # mutable SL (breakeven move); 0 => use order.sl
    be_armed: bool = False


@dataclass
class TradeEvent:
    ts: int
    inst_id: str
    side: str
    kind: str
    px: float
    notional: float
    pnl: float
    fee: float
    note: str = ""


@dataclass
class BacktestResult:
    equity_start: float
    equity_end: float
    max_dd: float
    max_dd_mtm: float = 0.0
    n_entries: int = 0
    n_tp1: int = 0
    n_tp2: int = 0
    n_sl: int = 0
    n_flat: int = 0
    trades: list[dict[str, Any]] = field(default_factory=list)
    parity: dict[str, Any] = field(default_factory=dict)
    daily: list[dict[str, Any]] = field(default_factory=list)


def _pnl(side: str, entry: float, exit_px: float, notional: float) -> float:
    if entry <= 0 or notional == 0:
        return 0.0
    if side == "long":
        ret = (exit_px - entry) / entry
    else:
        ret = (entry - exit_px) / entry
    return notional * ret


def _fee(notional: float, rate: float) -> float:
    return abs(notional) * float(rate)


def _adverse_exit_px(side: str, px: float, slip: float) -> float:
    """Conservative taker slip: worse fill vs trigger."""
    s = max(0.0, float(slip))
    if s <= 0 or px <= 0:
        return float(px)
    if side == "long":
        return float(px) * (1.0 - s)
    return float(px) * (1.0 + s)


class MopiEngine:
    def __init__(
        self,
        *,
        params: MopiParams,
        candles_1h: dict[str, list[list[str]]],
        candles_1m: dict[str, list[list[str]]] | None = None,
        candles_4h: dict[str, list[list[str]]] | None = None,
        funding_rates: dict[str, list[tuple[int, float]]] | None = None,
        offline: bool = True,
        path_start_ms: int | None = None,
        path_end_ms: int | None = None,
        fast: bool = True,
    ) -> None:
        self.p = params
        self.c1h = candles_1h
        # Trim 1m (and mid TF preload) to BT window ± pad — avoid multi-year RAM.
        win_start = path_start_ms
        win_end = path_end_ms
        raw_1m = candles_1m or {}
        if win_start is not None and win_end is not None:
            self.c1m = {
                inst: slice_candles_window(rows, win_start, win_end)
                for inst, rows in raw_1m.items()
            }
        else:
            self.c1m = dict(raw_1m)
        self.c4h: dict[str, list[list[str]]] = {}
        for inst, rows in candles_1h.items():
            if candles_4h and candles_4h.get(inst):
                self.c4h[inst] = candles_4h[inst]
            else:
                self.c4h[inst] = aggregate_4h_from_1h(rows)
        self.funding = funding_rates or {}
        preload: dict[tuple[str, str], list[list[str]]] = {}
        for inst, rows in self.c1h.items():
            if rows:
                preload[(inst, "1H")] = rows
        has_1m = False
        for inst, rows in self.c1m.items():
            if rows:
                preload[(inst, "1m")] = rows
                has_1m = True
        # fast+1m: skip mid-TF disk warm (drill 1H→1m only).
        self.fast = bool(fast) and has_1m
        if not self.fast:
            for inst in self.p.universe:
                for bar in ("30m", "15m", "5m"):
                    try:
                        rows = load_stored_candles(inst, bar) or []
                    except Exception:
                        rows = []
                    if rows and win_start is not None and win_end is not None:
                        rows = slice_candles_window(rows, win_start, win_end)
                    if rows:
                        preload[(inst, bar)] = rows
        from .intrabar import DRILL_1H_TO_1M, DRILL_AFTER_1H

        drill = DRILL_1H_TO_1M if self.fast else DRILL_AFTER_1H
        self.intra = AbsIntraResolver(
            preload=preload,
            offline=offline,
            allow_1s_fetch=False,
            forbid_disk_bars=frozenset({"1m"}),
            drill_after_1h=drill,
        )
        # Coarse path is always 1H; fills/TP/SL drill to 1m inside touched bars.
        self.path_bar = "1H"
        self.offline = offline
        self.equity = float(params.seed_equity)
        self.peak = self.equity
        self.max_dd = 0.0
        # Mark-to-market equity (realized + floating) — closer to live totalEq DD.
        self.peak_mtm = self.equity
        self.max_dd_mtm = 0.0
        self.working: list[WorkingOrder] = []
        self.positions: list[Position] = []
        self.trades: list[TradeEvent] = []
        self.n_entries = 0
        self.n_tp1 = 0
        self.n_tp2 = 0
        self.n_sl = 0
        self.n_flat = 0
        self.n_margin_reject = 0
        self.n_margin_shrink = 0
        self.n_be_arm = 0
        self.px_source_notes: set[str] = set()

    def _mark_dd(self) -> None:
        self.peak = max(self.peak, self.equity)
        if self.peak > 0:
            dd = (self.peak - self.equity) / self.peak
            self.max_dd = max(self.max_dd, dd)

    def _mark_dd_mtm(self, eq_mtm: float) -> None:
        self.peak_mtm = max(self.peak_mtm, eq_mtm)
        if self.peak_mtm > 0:
            dd = (self.peak_mtm - eq_mtm) / self.peak_mtm
            self.max_dd_mtm = max(self.max_dd_mtm, dd)

    def _path_step_ms(self) -> int:
        """Coarse MTM clock = 1H (same as fill/TP/SL scan)."""
        return 3_600_000

    def _1h_bar_at(self, inst: str, open_ts: int) -> Optional[list[str]]:
        import bisect

        step = 3_600_000
        aligned = int(open_ts) - (int(open_ts) % step)
        rows = self.c1h.get(inst) or []
        if not rows:
            return None
        cache = getattr(self, "_path_keys_cache", None)
        if cache is None:
            self._path_keys_cache = {}
            cache = self._path_keys_cache
        if inst not in cache:
            cache[inst] = [int(float(r[0])) for r in rows]
        keys = cache[inst]
        i = bisect.bisect_left(keys, aligned)
        if i >= len(keys) or keys[i] != aligned:
            return None
        return rows[i]

    def _adverse_px_window(
        self, inst: str, side: str, t0: int, t1: int
    ) -> Optional[float]:
        """Worst mark in [t0,t1): 1m aggregate, else full 1H if aligned.

        Matches path policy — coarse 1H, finest adverse bar = 1m.
        """
        t0, t1 = int(t0), int(t1)
        if t1 <= t0:
            return None
        rows_1m = self.intra.rows_window(inst, "1m", t0, t1, fetch=False)
        if not rows_1m and (self.c1m.get(inst) or []):
            from .intrabar import _slice

            rows_1m = _slice(self.c1m[inst], t0, t1)
        if rows_1m:
            try:
                if side == "short":
                    return max(float(r[2]) for r in rows_1m)
                return min(float(r[3]) for r in rows_1m)
            except Exception:
                pass
        if (t0 % 3_600_000 == 0) and (t1 - t0) >= 3_600_000:
            bar = self._1h_bar_at(inst, t0)
            if bar is not None:
                try:
                    return float(bar[2]) if side == "short" else float(bar[3])
                except Exception:
                    return None
        return None

    def _float_adverse(
        self,
        legs: list[tuple[str, str, float, float, int]],
        hour_open_ts: int,
    ) -> float:
        """Floating PnL at adverse extreme inside this 1H, only after each leg entry."""
        hour_end = int(hour_open_ts) + 3_600_000
        u = 0.0
        for inst, side, entry, notion, entry_ts in legs:
            if notion <= 1e-12 or entry <= 0:
                continue
            a0 = max(int(hour_open_ts), int(entry_ts))
            if a0 >= hour_end:
                continue
            px = self._adverse_px_window(inst, side, a0, hour_end)
            if px is None or px <= 0:
                continue
            u += _pnl(side, entry, px, notion)
        return u

    def _mtm_replay(
        self,
        t0: int,
        t1: int,
        *,
        eq0: float,
        legs0: list[tuple[str, str, float, float, int]],
        trades: list[TradeEvent],
    ) -> None:
        """1H MTM clock; adverse float via 1m inside hour (post-entry only)."""
        if t1 <= t0:
            self._mark_dd_mtm(eq0)
            return
        legs: list[tuple[str, str, float, float, int]] = list(legs0)
        eq = float(eq0)
        step = self._path_step_ms()
        evs = sorted(trades, key=lambda x: (int(x.ts), 0 if x.kind == "entry" else 1))
        ei = 0
        t = int(t0) - (int(t0) % step)
        while t < t1:
            pending: list[TradeEvent] = []
            while ei < len(evs) and int(evs[ei].ts) < t + step:
                tr = evs[ei]
                ei += 1
                if tr.kind == "entry":
                    legs.append(
                        (
                            tr.inst_id,
                            tr.side,
                            float(tr.px),
                            float(tr.notional),
                            int(tr.ts),
                        )
                    )
                    eq -= float(tr.fee)
                elif tr.kind == "funding":
                    eq += float(tr.pnl)
                else:
                    pending.append(tr)
            if legs:
                self._mark_dd_mtm(eq + self._float_adverse(legs, t))
            else:
                self._mark_dd_mtm(eq)
            for tr in pending:
                eq += float(tr.pnl) - float(tr.fee)
                need = float(tr.notional)
                nxt: list[tuple[str, str, float, float, int]] = []
                for inst, side, entry, notion, entry_ts in legs:
                    if need <= 1e-12 or inst != tr.inst_id or side != tr.side:
                        nxt.append((inst, side, entry, notion, entry_ts))
                        continue
                    take = min(notion, need)
                    left = notion - take
                    need -= take
                    if left > 1e-12:
                        nxt.append((inst, side, entry, left, entry_ts))
                legs = nxt
            if not legs and ei >= len(evs):
                self._mark_dd_mtm(eq)
                break
            if not legs and ei < len(evs):
                nxt_ts = int(evs[ei].ts)
                nt = nxt_ts - (nxt_ts % step)
                t = nt if nt > t else t + step
                continue
            t += step

    def _advance_path(self, t0: int, t1: int) -> None:
        """Fills and exits in time order; MTM replay after segment."""
        if t1 <= t0:
            return
        eq0 = float(self.equity)
        legs0 = [
            (
                p.order.inst_id,
                p.order.side,
                float(p.entry_px),
                float(p.notional) * float(p.remain_frac),
                int(p.entry_ts),
            )
            for p in self.positions
            if p.remain_frac > 1e-12
        ]
        n0 = len(self.trades)
        self._advance_fills_and_exits(t0, t1)
        self._mtm_replay(
            t0,
            t1,
            eq0=eq0,
            legs0=legs0,
            trades=self.trades[n0:],
        )

    def _mark_px_at(self, inst: str, ts: int) -> float:
        """Causal mark for uPnL / totalEq (1m close, else 1H)."""
        px, _src = price_at_decision(
            self.c1m.get(inst) or [],
            self.c1h.get(inst) or [],
            ts,
            rows_4h=self.c4h.get(inst) or [],
        )
        return float(px) if px and px > 0 else 0.0

    def _unrealized_at(self, ts: int) -> float:
        u = 0.0
        for pos in self.positions:
            if pos.remain_frac <= 1e-12:
                continue
            px = self._mark_px_at(pos.order.inst_id, ts)
            if px <= 0:
                continue
            u += _pnl(
                pos.order.side,
                pos.entry_px,
                px,
                pos.notional * pos.remain_frac,
            )
        return u

    def _total_eq_at(self, ts: int) -> float:
        if bool(self.p.size_from_mtm):
            return float(self.equity) + self._unrealized_at(ts)
        return float(self.equity)

    def _margin_used(self) -> float:
        if not bool(self.p.margin_lock):
            return 0.0
        return sum(
            self.p.margin_for_notional(p.notional * p.remain_frac)
            for p in self.positions
            if p.remain_frac > 1e-12
        )

    def _avail_margin_at(self, ts: int) -> float:
        """Approx free margin ≈ totalEq − locked margin (live-ish)."""
        return max(0.0, self._total_eq_at(ts) - self._margin_used())

    def _try_open_fill(
        self,
        wo: WorkingOrder,
        *,
        fill_ts: int,
        fill_px: float,
        fill_bar: str,
    ) -> bool:
        """Open one fill with MTM sizing + margin lock. False = rejected/skipped."""
        if self.equity <= 0:
            return False
        teq = self._total_eq_at(fill_ts)
        want_m = self.p.target_margin(teq, f2a=wo.order.f2a, f29a=wo.order.f29a)
        if want_m <= 0:
            return False
        if bool(self.p.margin_lock):
            avail = self._avail_margin_at(fill_ts)
            min_frac = max(0.0, float(self.p.min_margin_fill_frac))
            if avail < want_m * min_frac:
                self.n_margin_reject += 1
                self.trades.append(
                    TradeEvent(
                        ts=fill_ts,
                        inst_id=wo.order.inst_id,
                        side=wo.order.side,
                        kind="margin_reject",
                        px=fill_px,
                        notional=0.0,
                        pnl=0.0,
                        fee=0.0,
                        note=f"avail={avail:.4f}<want={want_m:.4f}",
                    )
                )
                return False
            if avail + 1e-12 < want_m:
                self.n_margin_shrink += 1
            margin = min(want_m, avail)
        else:
            margin = want_m
        notion = margin * float(self.p.lever)
        if notion <= 0:
            return False
        fee = _fee(notion, self.p.fee_maker)
        # Fee paid from equity; if equity can't cover fee, reject.
        if fee > self.equity + 1e-9:
            self.n_margin_reject += 1
            return False
        self.equity -= fee
        self._mark_dd()
        self.n_entries += 1
        self.trades.append(
            TradeEvent(
                ts=fill_ts,
                inst_id=wo.order.inst_id,
                side=wo.order.side,
                kind="entry",
                px=fill_px,
                notional=notion,
                pnl=0.0,
                fee=fee,
                note=f"{wo.order.level_kind}{wo.order.level_idx}:{fill_bar}",
            )
        )
        self.positions.append(
            Position(
                order=wo.order,
                entry_ts=fill_ts,
                entry_px=fill_px,
                notional=notion,
                remain_frac=1.0,
                t1_done=bool(self.p.tp_skip_t1),
                equity_at_entry=self.equity + fee,
                active_sl=float(wo.order.sl),
                be_armed=False,
            )
        )
        return True

    def _advance_fills_and_exits(self, t0: int, t1: int) -> None:
        """Discover limit fills in (t0,t1), apply exits before each fill, then fill."""
        pending: list[tuple[int, WorkingOrder, float, str]] = []
        still: list[WorkingOrder] = []
        for wo in self.working:
            if wo.placed_ts >= t1:
                still.append(wo)
                continue
            until = min(t1, wo.expire_ts)
            hit = self.intra.resolve_limit_fill(
                wo.order.inst_id,
                side=wo.order.side,
                limit=wo.order.entry,
                after_ts=wo.placed_ts,
                until_ts=until,
                prefer_coarse="1H",
            )
            if hit is None:
                if wo.expire_ts > t1:
                    still.append(wo)
                continue
            fill_ts, fill_px, fill_bar = hit
            if fill_ts >= t1:
                still.append(wo)
                continue
            pending.append((int(fill_ts), wo, float(fill_px), str(fill_bar)))
        pending.sort(key=lambda x: x[0])

        cursor = int(t0)
        for fill_ts, wo, fill_px, fill_bar in pending:
            if fill_ts > cursor:
                self._manage_positions(cursor, fill_ts)
            opened = self._try_open_fill(
                wo, fill_ts=fill_ts, fill_px=fill_px, fill_bar=fill_bar
            )
            if not opened and wo.expire_ts > t1:
                # Insufficient margin now — keep resting for a later segment.
                still.append(wo)
            cursor = max(cursor, fill_ts)
        if cursor < t1:
            self._manage_positions(cursor, t1)
        self.working = still

    def _close_part(
        self,
        pos: Position,
        *,
        ts: int,
        px: float,
        frac: float,
        kind: str,
        fee_rate: float,
        note: str = "",
        apply_slip: bool = True,
    ) -> None:
        use = min(frac, pos.remain_frac)
        if use <= 0:
            return
        fill_px = (
            _adverse_exit_px(pos.order.side, px, self.p.exit_slip)
            if apply_slip
            else float(px)
        )
        notion = pos.notional * use
        pnl = _pnl(pos.order.side, pos.entry_px, fill_px, notion)
        fee = _fee(notion, fee_rate)
        self.equity += pnl - fee
        self._mark_dd()
        self.trades.append(
            TradeEvent(
                ts=ts,
                inst_id=pos.order.inst_id,
                side=pos.order.side,
                kind=kind,
                px=fill_px,
                notional=notion,
                pnl=pnl,
                fee=fee,
                note=note,
            )
        )
        pos.remain_frac -= use
        if kind == "tp1":
            self.n_tp1 += 1
        elif kind == "tp2":
            self.n_tp2 += 1
        elif kind == "sl":
            self.n_sl += 1
        elif kind == "flat":
            self.n_flat += 1

    def _flatten_all(self, ts: int, px_by_inst: dict[str, float], *, reason: str) -> None:
        for pos in list(self.positions):
            if pos.remain_frac <= 0:
                continue
            px = px_by_inst.get(pos.order.inst_id) or pos.entry_px
            self._close_part(
                pos,
                ts=ts,
                px=px,
                frac=pos.remain_frac,
                kind="flat",
                fee_rate=self.p.fee_taker,
                note=reason,
            )
        self.positions = [p for p in self.positions if p.remain_frac > 1e-12]

    def _cancel_working(self) -> None:
        self.working.clear()

    def _place_day(self, place_ts: int) -> None:
        if self.equity <= 0:
            return
        expire = place_ts + self.p.max_hold_ms
        for inst in self.p.universe:
            rows_1h = self.c1h.get(inst) or []
            rows_4h = self.c4h.get(inst) or []
            rows_1m = self.c1m.get(inst) or []
            if not rows_1h or not rows_4h:
                continue
            px, src = price_at_decision(
                rows_1m, rows_1h, place_ts, rows_4h=rows_4h
            )
            self.px_source_notes.add(src)
            if px <= 0:
                continue
            # Only fully closed bars before place_ts (no forming 4H/1H).
            end_4h = end_i_closed_before(rows_4h, place_ts, 14_400_000)
            atr_abs, atr_p = atr_pct(rows_4h, end_4h, self.p.atr_period)
            if atr_abs <= 0:
                continue
            grade = grade_atr_pct(inst, atr_p, self.p)
            anchor = build_4h_anchor(
                rows_4h, end_i=end_4h, px=px, atr=atr_abs, params=self.p
            )
            end_1h = end_i_closed_before(rows_1h, place_ts, 3_600_000)
            b1 = bias_1h(rows_1h, end_i=end_1h, px=px, params=self.p)
            c24 = close_24h_ago(rows_1h, place_ts)
            ret_24h = ((px - c24) / c24) if c24 and c24 > 0 else 0.0
            # Notional placeholder; resized at fill from then-current equity.
            orders = build_ladders(
                inst_id=inst,
                px=px,
                atr=atr_abs,
                grade=grade,
                anchor=anchor,
                bias_1h=b1,
                equity=self.equity,
                ret_24h=ret_24h,
                params=self.p,
            )
            for od in orders:
                self.working.append(
                    WorkingOrder(order=od, placed_ts=place_ts, expire_ts=expire)
                )

    def _funding_rate(self, inst: str, fund_ts: int) -> float | None:
        series = self.funding.get(inst) or []
        if not series:
            return None
        best: float | None = None
        best_d: int | None = None
        # Match OKX settlement near BJ 08:00 (allow ±4h for timestamp skew).
        window = 4 * 3_600_000
        for t, r in series:
            d = abs(int(t) - int(fund_ts))
            if d <= window and (best_d is None or d < best_d):
                best_d = d
                best = float(r)
        return best

    def _apply_funding(self, fund_ts: int) -> None:
        """Charge funding on open notional at BJ 08:00 if rate series present."""
        for pos in self.positions:
            if pos.remain_frac <= 0:
                continue
            rate = self._funding_rate(pos.order.inst_id, fund_ts)
            if rate is None:
                continue
            notion = pos.notional * pos.remain_frac
            # OKX: long pays when rate>0
            if pos.order.side == "long":
                pay = notion * rate
            else:
                pay = -notion * rate
            self.equity -= pay
            self._mark_dd()
            self.trades.append(
                TradeEvent(
                    ts=fund_ts,
                    inst_id=pos.order.inst_id,
                    side=pos.order.side,
                    kind="funding",
                    px=0.0,
                    notional=notion,
                    pnl=-pay,
                    fee=0.0,
                    note=f"rate={rate}",
                )
            )

    def _path_rows(self, inst: str, t0: int, t1: int) -> list[list[str]]:
        from .intrabar import _slice

        return _slice(self.c1h.get(inst) or [], t0, t1)

    def _sl_px(self, pos: Position) -> float:
        return float(pos.active_sl) if pos.active_sl > 0 else float(pos.order.sl)

    def _be_trigger_px(self, pos: Position) -> float | None:
        """Price that arms breakeven: entry ± be_at_r * R (R from original SL)."""
        be_r = float(self.p.be_at_r)
        if be_r <= 0 or pos.be_armed:
            return None
        entry = float(pos.entry_px)
        r = abs(entry - float(pos.order.sl))
        if r <= 0:
            return None
        if pos.order.side == "long":
            return entry + be_r * r
        return entry - be_r * r

    def _manage_positions(self, t0: int, t1: int) -> None:
        alive: list[Position] = []
        for pos in self.positions:
            if pos.remain_frac <= 1e-12:
                continue
            until = min(t1, pos.entry_ts + self.p.max_hold_ms)
            cursor = max(t0, pos.entry_ts)
            cur = pos
            while cur.remain_frac > 1e-12 and cursor < until:
                # Option 2: arm breakeven when +be_at_r * R touched (before TP/SL).
                be_px = self._be_trigger_px(cur)
                if be_px is not None:
                    armed = self.intra.resolve_exit(
                        cur.order.inst_id,
                        side=cur.order.side,
                        entry_ts=cursor,
                        until_ts=until,
                        sl=self._sl_px(cur),
                        tp=be_px,
                        prefer_coarse="1H",
                        drill_to_1m=True,
                    )
                    if armed is None:
                        break
                    ts, px, kind, bar = armed
                    if ts >= t1:
                        break
                    if kind == "sl":
                        self._close_part(
                            cur,
                            ts=ts,
                            px=px,
                            frac=cur.remain_frac,
                            kind="sl",
                            fee_rate=self.p.fee_taker,
                            note=bar,
                        )
                        break
                    # Favorable touch → SL to entry (breakeven).
                    cur.active_sl = float(cur.entry_px)
                    cur.be_armed = True
                    self.n_be_arm += 1
                    cursor = ts + 1
                    continue

                if not cur.t1_done and float(self.p.tp_t1_frac) > 1e-12:
                    tp = cur.order.tp1
                    want = "tp1"
                else:
                    tp = cur.order.tp2
                    want = "tp2"
                resolved = self.intra.resolve_exit(
                    cur.order.inst_id,
                    side=cur.order.side,
                    entry_ts=cursor,
                    until_ts=until,
                    sl=self._sl_px(cur),
                    tp=tp,
                    prefer_coarse="1H",
                    drill_to_1m=True,
                )
                if resolved is None:
                    break
                ts, px, kind, bar = resolved
                if ts >= t1:
                    # exit after this segment — keep for later
                    break
                if kind == "sl":
                    self._close_part(
                        cur,
                        ts=ts,
                        px=px,
                        frac=cur.remain_frac,
                        kind="sl",
                        fee_rate=self.p.fee_taker,
                        note=("be:" + bar) if cur.be_armed else bar,
                    )
                    break
                # tp
                if want == "tp1":
                    self._close_part(
                        cur,
                        ts=ts,
                        px=px,
                        frac=self.p.tp_t1_frac,
                        kind="tp1",
                        fee_rate=self.p.fee_taker,
                        note=bar,
                    )
                    cur.t1_done = True
                    cursor = ts + 1
                    continue
                self._close_part(
                    cur,
                    ts=ts,
                    px=px,
                    frac=cur.remain_frac,
                    kind="tp2",
                    fee_rate=self.p.fee_taker,
                    note=bar,
                )
                break
            if cur.remain_frac > 1e-12:
                alive.append(cur)
        self.positions = alive

    def run(
        self,
        start_ms: int,
        end_ms: int,
        *,
        on_day: Any = None,
    ) -> BacktestResult:
        hh, mm = self.p.place_hhmm_bj
        places = set(iter_place_times(start_ms, end_ms, hh=hh, mm=mm))
        # All OKX funding stamps in window (typically 00/08/16 UTC); spec places at BJ 08:20
        # after the BJ-08:00 (=UTC 00:00) settlement.
        fund_times: set[int] = set()
        for series in self.funding.values():
            for t, _r in series:
                if start_ms <= int(t) < end_ms:
                    fund_times.add(int(t))
        # Always include BJ 08:00 markers even if series sparse
        fh, fm = self.p.funding_hhmm_bj
        fund_times |= set(iter_place_times(start_ms, end_ms, hh=fh, mm=fm))
        events = sorted(places | fund_times | {end_ms})

        daily: list[dict[str, Any]] = []
        prev_eq = self.equity
        prev_t = start_ms
        place_list = sorted(places)
        n_days = len(place_list)
        day_i = 0
        seed = float(self.p.seed_equity)

        for ev in events:
            if self.equity <= 0:
                break
            if ev > prev_t:
                self._advance_path(prev_t, ev)

            if ev in fund_times and ev < end_ms:
                self._apply_funding(ev)
                legs = [
                    (
                        p.order.inst_id,
                        p.order.side,
                        float(p.entry_px),
                        float(p.notional) * float(p.remain_frac),
                        int(p.entry_ts),
                    )
                    for p in self.positions
                    if p.remain_frac > 1e-12
                ]
                hour_ts = int(ev) - (int(ev) % 3_600_000)
                self._mark_dd_mtm(
                    self.equity + self._float_adverse(legs, hour_ts)
                    if legs
                    else self.equity
                )

            if ev in places:
                px_map: dict[str, float] = {}
                for inst in self.p.universe:
                    px, src = price_at_decision(
                        self.c1m.get(inst) or [],
                        self.c1h.get(inst) or [],
                        ev,
                        rows_4h=self.c4h.get(inst) or [],
                    )
                    if px > 0:
                        px_map[inst] = px
                        self.px_source_notes.add(src)
                if self.positions:
                    self._flatten_all(ev, px_map, reason="bj0820_flatten")
                self._cancel_working()
                self._place_day(ev)
                self._mark_dd_mtm(self.equity)
                day_i += 1
                day_row = {
                    "ts": ev,
                    "equity": round(self.equity, 4),
                    "day_pnl": round(self.equity - prev_eq, 4),
                    "n_working": len(self.working),
                    "n_pos": len(self.positions),
                    "day_i": day_i,
                    "n_days": n_days,
                    "ret_pct": round(
                        (self.equity / seed - 1.0) * 100.0 if seed else 0.0, 4
                    ),
                    "dd_pct": round(self.max_dd * 100.0, 4),
                    "n_entries": int(self.n_entries),
                    "n_sl": int(self.n_sl),
                    "n_tp1": int(self.n_tp1),
                    "n_tp2": int(self.n_tp2),
                    "n_flat": int(self.n_flat),
                }
                daily.append(day_row)
                if on_day is not None:
                    try:
                        on_day(day_row)
                    except Exception:
                        pass
                prev_eq = self.equity

            prev_t = ev

        if end_ms not in places:
            px_map = {}
            for inst in self.p.universe:
                px, _ = price_at_decision(
                    self.c1m.get(inst) or [],
                    self.c1h.get(inst) or [],
                    end_ms,
                    rows_4h=self.c4h.get(inst) or [],
                )
                if px > 0:
                    px_map[inst] = px
            self._flatten_all(end_ms, px_map, reason="window_end")
            self._cancel_working()

        parity = {
            "aligned": [
                "universe BTC/ETH/SOL only",
                "BJ 08:20 place + 24h flatten",
                "closed bars only before decision (no forming 4H/1H)",
                "ATR4h Wilder(14) + fixed thresholds + F2a/F29a",
                "F9b ladders; far=first swing >0.6ATR beyond near else +/-1.5ATR",
                "trend filter",
                f"trend_filter_mode={self.p.trend_filter_mode}",
                "SL/TP R-multiple with T1 half / T2 rest",
                "maker entry / taker exit (exit_slip default 0)",
                "size from totalEq (realized+mark uPnL) when size_from_mtm",
                "margin lock: avail~totalEq-used; shrink/reject if short",
                "fills sorted by touch time; exits applied before later fills",
                "limit/TP/SL: 1H scan -> drill to 1m",
                "decision px = closed 1m (fallback 1H)",
                "OKX 8h funding when series loaded",
                "max_dd=realized; max_dd_mtm=realized+adverse floating on path bar",
            ],
            "approx": [
                f"decision_px_sources={sorted(self.px_source_notes)}",
                "no orderbook depth / queue",
                f"exit_slip={self.p.exit_slip}",
                f"path_bar=1H; drill={'1H->1m' if self.fast else '30m->15m->5m->1m'}",
                "OKX vs Gate price feed may differ",
                "MTM DD: 1H clock; adverse via 1m post-entry inside hour",
                "margin model ignores cross/iso & IM/MM tiers",
                *self.intra.approx_notes[:20],
            ],
            "not_done": ["random12"],
            "fast_drill": bool(self.fast),
            "exit_opts": {
                "tp_skip_t1": bool(self.p.tp_skip_t1),
                "tp_t1_frac": float(self.p.tp_t1_frac),
                "be_at_r": float(self.p.be_at_r),
                "n_be_arm": int(self.n_be_arm),
            },
            "intra_fallback_n": self.intra.n_fallback,
            "intra_by_bar": dict(self.intra.n_by_bar),
            "f2a_ref": dict(self.p.f2a_mult),
            "funding_events": sum(1 for t in self.trades if t.kind == "funding"),
            "margin_reject_n": int(self.n_margin_reject),
            "margin_shrink_n": int(self.n_margin_shrink),
            "max_dd_realized": float(self.max_dd),
            "max_dd_mtm": float(self.max_dd_mtm),
        }
        return BacktestResult(
            equity_start=float(self.p.seed_equity),
            equity_end=float(self.equity),
            max_dd=float(self.max_dd),
            max_dd_mtm=float(self.max_dd_mtm),
            n_entries=self.n_entries,
            n_tp1=self.n_tp1,
            n_tp2=self.n_tp2,
            n_sl=self.n_sl,
            n_flat=self.n_flat,
            trades=[asdict(t) for t in self.trades],
            parity=parity,
            daily=daily,
        )


def run_backtest(
    *,
    start_ms: int,
    end_ms: int,
    candles_1h: dict[str, list[list[str]]],
    candles_1m: dict[str, list[list[str]]] | None = None,
    candles_4h: dict[str, list[list[str]]] | None = None,
    funding_rates: dict[str, list[tuple[int, float]]] | None = None,
    params: MopiParams | None = None,
    offline: bool = True,
    on_day: Any = None,
    fast: bool = True,
) -> BacktestResult:
    eng = MopiEngine(
        params=params or load_params(),
        candles_1h=candles_1h,
        candles_1m=candles_1m,
        candles_4h=candles_4h,
        funding_rates=funding_rates,
        offline=offline,
        path_start_ms=start_ms,
        path_end_ms=end_ms,
        fast=fast,
    )
    return eng.run(start_ms, end_ms, on_day=on_day)
