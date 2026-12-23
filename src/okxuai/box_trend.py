"""Trend-box + floating-profit pyramid (separate from dense friction).

Phase A — inside trend box:
  up → buy support zone; down → sell resistance zone (optional hard TP)
Phase B — floating MFE ≥ trigger*width arms pyramid:
  clear hard TP; add on pullback from fav extreme; delay BE until trail/max lots
Phase C — with-trend breakout:
  do NOT flatten; trail and optional breakout add

Opposite-side box break still stops the book.
Note: on XAU 1H ~1y, hard-TP baseline often beats pyramid on score; keep pyramid optional.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from .box import Box
from .box_v2 import scan_boxes_v2


@dataclass
class TrendLot:
    side: int
    entry: float
    qty: float
    tp: float  # 0 = no hard TP (trail only)
    sl: float
    box_start: int
    tag: str = "entry"  # entry|pyramid|breakout


@dataclass
class BoxTrendResult:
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
    n_up_boxes: int = 0
    n_down_boxes: int = 0
    pyramid_adds: int = 0
    breakout_adds: int = 0
    avg_hold_bars: float = 0.0
    sharpe_like: float = 0.0
    calmar_like: float = 0.0

    def score(self) -> float:
        return self.ret_pct / max(self.max_dd_pct, 0.01)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = self.score()
        d["win_rate"] = (self.wins / self.trades) if self.trades else 0.0
        return d


def _sma(candles: list[list[str]], i: int, n: int) -> float:
    a = max(0, i - n)
    xs = [float(c[4]) for c in candles[a:i]]
    return sum(xs) / len(xs) if xs else float(candles[i][4])


def trend_of_box(
    candles: list[list[str]],
    box: Box,
    *,
    sma_n: int = 24,
    min_slope: float = 0.0003,
) -> str:
    """SMA-regime tag for overlay — not a structural 'trend box'.

    Pure dense/chop boxes (very low ER) need a stronger SMA slope; otherwise
    they stay untagged and trade as normal dense friction only.
    """
    from .box_v2 import _window_er

    det = box.detect_i if box.detect_i >= 0 else box.start_i
    if det < sma_n + 2 or det >= len(candles):
        return ""
    s0 = _sma(candles, det - sma_n, sma_n)
    s1 = _sma(candles, det, sma_n)
    if s0 <= 0:
        return ""
    rel = (s1 - s0) / s0
    end = min(max(det + 1, box.start_i + 4), len(candles))
    er = _window_er(candles, box.start_i, end)
    # Dense horizontal chop: raise the bar so mild SMA drift ≠ trend overlay
    need = float(min_slope)
    if er <= 0.12:
        need = max(need * 2.0, 0.012)
    if rel > need:
        return "up"
    if rel < -need:
        return "down"
    return ""


def tag_trend_boxes(
    candles: list[list[str]],
    boxes: list[Box],
    *,
    sma_n: int = 24,
    min_slope: float = 0.0003,
) -> list[Box]:
    out: list[Box] = []
    for b in boxes:
        t = trend_of_box(candles, b, sma_n=sma_n, min_slope=min_slope)
        if not t:
            continue
        b.kind = t
        out.append(b)
    return out


def trend_plan(
    box: Box,
    *,
    entry_frac: float = 0.30,
    rail_buffer: float = 1.0,
    tp_frac: float = 0.55,
    pyramid: bool = False,
    pyramid_trigger_frac: float = 0.25,
    max_lots: int = 1,
) -> dict[str, Any]:
    width = box.width
    ef = min(max(entry_frac, 0.12), 0.45)
    tf = min(max(tp_frac, 0.25), 1.0)
    base: dict[str, Any] = {
        "pyramid": pyramid,
        "pyramid_trigger_frac": pyramid_trigger_frac,
        "max_lots": max_lots,
        "box": box.to_dict(),
    }
    if box.kind == "up":
        entry_hi = box.low + width * ef
        tp = min(box.high - rail_buffer, box.low + width * tf)
        base.update(
            {
                "kind": "up",
                "side": "buy",
                "entry_zone": [round(box.low, 1), round(entry_hi, 1)],
                "tp": round(tp, 1),
                "sl_break": round(box.low, 1),
            }
        )
        return base
    if box.kind == "down":
        entry_lo = box.high - width * ef
        tp = max(box.low + rail_buffer, box.high - width * tf)
        base.update(
            {
                "kind": "down",
                "side": "sell",
                "entry_zone": [round(entry_lo, 1), round(box.high, 1)],
                "tp": round(tp, 1),
                "sl_break": round(box.high, 1),
            }
        )
        return base
    base.update({"kind": "", "side": ""})
    return base


def run_box_trend(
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
    min_box_width: float = 18.0,
    sma_n: int = 48,
    entry_frac: float = 0.25,
    rail_buffer: float = 1.0,
    tp_frac: float = 0.45,
    break_buffer_pct: float = 0.02,
    # --- pyramid / one-sided ---
    pyramid: bool = False,
    max_lots: int = 3,
    pyramid_trigger_frac: float = 0.25,  # need +trigger*width float profit (pts)
    pyramid_pullback_frac: float = 0.10,  # add after pullback from favorable extreme
    pyramid_scale: float = 0.7,  # size vs first lot
    trail_activate_frac: float = 0.35,
    trail_gap_frac: float = 0.18,
    ride_breakout: bool = True,
    breakout_add: bool = True,
    # first target: take partial or skip when pyramiding
    use_hard_tp: bool = True,
    # money
    lever: float = 20.0,
    margin: float = 100.0,
    fee_rate: float = 0.0002,
    ct_val: float = 0.001,
    bar_minutes: int = 60,
    # back-compat alias
    max_lots_per_box: Optional[int] = None,
    add_on_frac: float = 0.15,
) -> BoxTrendResult:
    if max_lots_per_box is not None and not pyramid:
        max_lots = max_lots_per_box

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
    boxes = [b for b in boxes if b.width >= min_box_width]
    boxes = tag_trend_boxes(candles, boxes, sma_n=sma_n)

    bar_box: dict[int, Box] = {}
    for b in boxes:
        trade_from = b.detect_i if b.detect_i >= 0 else b.start_i
        for i in range(max(trade_from, b.start_i), min(b.end_i, len(candles))):
            bar_box[i] = b

    equity = margin
    peak = margin
    max_dd = 0.0
    fee_paid = 0.0
    trades = wins = fills = tp_hits = sl_hits = 0
    pyramid_adds = breakout_adds = 0
    hold_sum = 0.0
    lots: list[TrendLot] = []
    lot_open_i: list[int] = []
    boxes_traded: set[int] = set()
    equity_series: list[float] = []
    notional = margin * lever
    n_up = sum(1 for b in boxes if b.kind == "up")
    n_down = sum(1 for b in boxes if b.kind == "down")

    start_i = 30
    prev_c = float(candles[start_i - 1][4]) if start_i else float(candles[0][4])
    active_key: Optional[int] = None
    side_dir = 0
    base_qty = 0.0
    fav_ext = 0.0  # best favorable extreme since entry
    pyramid_armed = False
    in_breakout = False
    trail_on = False
    last_add_px = 0.0

    def mtm(px: float) -> float:
        return sum(L.side * L.qty * ct_val * (px - L.entry) for L in lots)

    def avg_entry() -> float:
        q = sum(L.qty for L in lots)
        if q <= 0:
            return 0.0
        return sum(L.entry * L.qty for L in lots) / q

    def float_pts(px: float) -> float:
        if not lots:
            return 0.0
        ae = avg_entry()
        return side_dir * (px - ae)

    def set_all_sl(sl: float) -> None:
        for L in lots:
            if side_dir > 0:
                L.sl = max(L.sl, sl)
            else:
                L.sl = min(L.sl, sl)

    def close_at(idx: int, px: float, reason: str) -> None:
        nonlocal equity, fee_paid, trades, wins, fills, tp_hits, sl_hits, hold_sum
        L = lots.pop(idx)
        opened = lot_open_i.pop(idx)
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

    def flatten(px: float, reason: str) -> None:
        while lots:
            close_at(0, px, reason)

    def open_lot(side: int, px: float, box: Box, *, tag: str, qty_mult: float = 1.0) -> bool:
        nonlocal fills, fee_paid, equity, base_qty, last_add_px
        nonlocal pyramid_adds, breakout_adds, side_dir, fav_ext
        if len(lots) >= max_lots:
            return False
        plan = trend_plan(box, entry_frac=entry_frac, rail_buffer=rail_buffer, tp_frac=tp_frac)
        # Hybrid: entry keeps hard TP until pyramid arms (then TP cleared); adds are trail-only.
        hard_tp = 0.0
        if tag == "entry" and use_hard_tp:
            hard_tp = float(plan["tp"])
        elif tag != "entry" and use_hard_tp and not pyramid:
            if side > 0:
                hard_tp = px + box.width * tp_frac * 0.8
            else:
                hard_tp = px - box.width * tp_frac * 0.8

        if hard_tp > 0:
            if side > 0 and hard_tp <= px:
                hard_tp = 0.0
            if side < 0 and hard_tp >= px:
                hard_tp = 0.0

        pad = box.width * break_buffer_pct
        sl = box.low - pad if side > 0 else box.high + pad
        # size
        if base_qty <= 0:
            qty = max(1.0, (notional / max(max_lots, 1)) / (px * ct_val))
            base_qty = qty
        else:
            qty = max(1.0, base_qty * qty_mult)

        fee = qty * ct_val * px * fee_rate
        fee_paid += fee
        equity -= fee
        lots.append(
            TrendLot(side=side, entry=px, qty=qty, tp=hard_tp, sl=sl, box_start=box.start_i, tag=tag)
        )
        lot_open_i.append(i)
        fills += 1
        boxes_traded.add(box.start_i)
        side_dir = side
        last_add_px = px
        if tag == "pyramid":
            pyramid_adds += 1
        elif tag == "breakout":
            breakout_adds += 1
        if fav_ext == 0.0:
            fav_ext = px
        return True

    def reset_pos_state() -> None:
        nonlocal active_key, side_dir, base_qty, fav_ext, pyramid_armed, in_breakout, trail_on, last_add_px
        active_key = None
        side_dir = 0
        base_qty = 0.0
        fav_ext = 0.0
        pyramid_armed = False
        in_breakout = False
        trail_on = False
        last_add_px = 0.0

    for i in range(start_i, len(candles)):
        _o, h, l, c = map(float, candles[i][1:5])
        box = bar_box.get(i)
        eq_mark = equity + mtm(c)
        peak = max(peak, eq_mark)
        max_dd = max(max_dd, (peak - eq_mark) / peak * 100 if peak > 0 else 0.0)
        equity_series.append(eq_mark)

        # orphan positions after box ends: if riding breakout keep; else flatten
        if box is None:
            if lots:
                if pyramid and ride_breakout and in_breakout and side_dir != 0:
                    # continue trail outside box
                    if side_dir > 0:
                        fav_ext = max(fav_ext, h)
                        if float_pts(c) >= 5:
                            trail_on = True
                        if trail_on:
                            gap = max(5.0, trail_gap_frac * max(fav_ext - avg_entry(), 8.0))
                            set_all_sl(fav_ext - gap)
                        if lots and l <= lots[0].sl:
                            flatten(lots[0].sl, "sl")
                            reset_pos_state()
                    else:
                        fav_ext = min(fav_ext, l) if fav_ext else l
                        if float_pts(c) >= 5:
                            trail_on = True
                        if trail_on:
                            gap = max(5.0, trail_gap_frac * max(avg_entry() - fav_ext, 8.0))
                            set_all_sl(fav_ext + gap)
                        if lots and h >= lots[0].sl:
                            flatten(lots[0].sl, "sl")
                            reset_pos_state()
                else:
                    flatten(c, "sl")
                    reset_pos_state()
            else:
                reset_pos_state()
            prev_c = c
            continue

        key = box.start_i
        width = max(box.width, 1e-9)
        pad = width * break_buffer_pct

        if key != active_key and not (lots and in_breakout):
            if lots:
                flatten(c, "sl")
            reset_pos_state()
            active_key = key

        # --- box break ---
        broke_up = h > box.high + pad
        broke_dn = l < box.low - pad
        if broke_up or broke_dn:
            if lots and side_dir > 0 and broke_dn:
                flatten(min(c, box.low - pad), "sl")
                reset_pos_state()
            elif lots and side_dir < 0 and broke_up:
                flatten(max(c, box.high + pad), "sl")
                reset_pos_state()
            elif lots and pyramid and ride_breakout:
                in_breakout = True
                trail_on = True
                gap = trail_gap_frac * width
                if side_dir > 0 and broke_up:
                    set_all_sl(max(avg_entry(), box.mid))
                    if breakout_add and len(lots) < max_lots and float_pts(c) > 0:
                        if abs(c - last_add_px) >= 1.0:
                            open_lot(+1, max(c, box.high), box, tag="breakout", qty_mult=pyramid_scale)
                elif side_dir < 0 and broke_dn:
                    set_all_sl(min(avg_entry(), box.mid))
                    if breakout_add and len(lots) < max_lots and float_pts(c) > 0:
                        if abs(c - last_add_px) >= 1.0:
                            open_lot(-1, min(c, box.low), box, tag="breakout", qty_mult=pyramid_scale)
            elif lots:
                flatten(c, "sl")
                reset_pos_state()
            # still allow trail management below if riding
            if not lots:
                prev_c = c
                continue

        # --- entries / pyramid adds (BEFORE trail stop, avoid same-bar stop-out) ---
        # Arm on floating MFE; add only on pullback from fav extreme (room for add before BE).
        ef = min(max(entry_frac, 0.12), 0.45)
        trig_pts = pyramid_trigger_frac * width
        pb_pts = max(1.0, pyramid_pullback_frac * width)
        min_add_gap = max(1.0, trig_pts * 0.2)

        if box.kind == "up":
            zone_hi = box.low + width * ef
            if not lots and l <= zone_hi:
                fill_px = min(max(c, box.low), zone_hi)
                open_lot(+1, fill_px, box, tag="entry", qty_mult=1.0)
                active_key = key
                fav_ext = fill_px
            elif pyramid and lots and side_dir > 0 and len(lots) < max_lots:
                mfe_now = max(float_pts(h), float_pts(c), float_pts(fav_ext) if fav_ext else 0.0)
                if mfe_now >= trig_pts * len(lots):
                    pyramid_armed = True
                # pullback add: dipped from fav_ext but still green on fill
                if (
                    pyramid_armed
                    and fav_ext > 0
                    and (fav_ext - min(l, c)) >= pb_pts
                    and float_pts(c) > 0
                    and abs(c - last_add_px) >= min_add_gap
                ):
                    add_px = min(c, fav_ext - pb_pts * 0.5)
                    open_lot(+1, add_px, box, tag="pyramid", qty_mult=pyramid_scale)
        elif box.kind == "down":
            zone_lo = box.high - width * ef
            if not lots and h >= zone_lo:
                fill_px = max(min(c, box.high), zone_lo)
                open_lot(-1, fill_px, box, tag="entry", qty_mult=1.0)
                active_key = key
                fav_ext = fill_px
            elif pyramid and lots and side_dir < 0 and len(lots) < max_lots:
                mfe_now = max(float_pts(l), float_pts(c), float_pts(fav_ext) if fav_ext else 0.0)
                if mfe_now >= trig_pts * len(lots):
                    pyramid_armed = True
                if (
                    pyramid_armed
                    and fav_ext > 0
                    and (max(h, c) - fav_ext) >= pb_pts
                    and float_pts(c) > 0
                    and abs(c - last_add_px) >= min_add_gap
                ):
                    add_px = max(c, fav_ext + pb_pts * 0.5)
                    open_lot(-1, add_px, box, tag="pyramid", qty_mult=pyramid_scale)

        # --- manage stops / trail (use prior fav extreme; delay BE until trail or max adds) ---
        if lots:
            prev_fav = fav_ext
            if side_dir > 0:
                fav_ext = max(fav_ext, h)
            else:
                fav_ext = min(fav_ext, l) if fav_ext else l

            if pyramid:
                mfe_arm = float_pts(fav_ext) if fav_ext else float_pts(c)
                if mfe_arm >= trig_pts:
                    if not pyramid_armed:
                        # switch runner to trail mode: clear hard TPs so adds can work
                        for L in lots:
                            L.tp = 0.0
                    pyramid_armed = True

            # lock BE only after book is full OR trail threshold — leave room for pullback adds
            if pyramid and pyramid_armed and (
                len(lots) >= max_lots or float_pts(c) >= trail_activate_frac * width
            ):
                be = avg_entry() + (0.3 if side_dir > 0 else -0.3)
                set_all_sl(be)

            if pyramid and pyramid_armed and float_pts(c) >= trail_activate_frac * width:
                trail_on = True
            if trail_on and prev_fav:
                gap = trail_gap_frac * width
                if side_dir > 0:
                    set_all_sl(prev_fav - gap)
                else:
                    set_all_sl(prev_fav + gap)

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
            if not lots:
                reset_pos_state()
                active_key = key

        prev_c = c


    if lots:
        flatten(float(candles[-1][4]), "sl")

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

    return BoxTrendResult(
        params={
            "strategy": "box_trend",
            "pyramid": pyramid,
            "sma_n": sma_n,
            "entry_frac": entry_frac,
            "tp_frac": tp_frac,
            "max_lots": max_lots,
            "pyramid_trigger_frac": pyramid_trigger_frac,
            "pyramid_pullback_frac": pyramid_pullback_frac,
            "pyramid_scale": pyramid_scale,
            "trail_activate_frac": trail_activate_frac,
            "trail_gap_frac": trail_gap_frac,
            "ride_breakout": ride_breakout,
            "breakout_add": breakout_add,
            "lever": lever,
            "margin": margin,
            "min_box_width": min_box_width,
            "mode": "up_long_down_short_pyramid" if pyramid else "up_long_down_short",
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
        n_up_boxes=n_up,
        n_down_boxes=n_down,
        pyramid_adds=pyramid_adds,
        breakout_adds=breakout_adds,
        avg_hold_bars=(hold_sum / trades) if trades else 0.0,
        sharpe_like=sharpe,
        calmar_like=ret_pct / max_dd if max_dd > 1e-6 else (ret_pct if ret_pct > 0 else 0.0),
    )
