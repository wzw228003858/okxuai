"""Live ETH soft-avg scalp — weekend-only, high-frequency small TP.

Backtest twin: scripts/search_eth_profit_20.py (soft_tp / equal-size adds).
Capital default 500U; only trades Beijing Sat/Sun; flattens outside weekend.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from .client import OkxClient
from .history import ensure_candles
from .live_common import closed_candles_only
from .paths import app_root
from .xau_scalp import _ema, size_contracts

log = logging.getLogger("okxuai.live_eth_soft_avg")

INST_DEFAULT = "ETH-USDT-SWAP"
PREFIX = "esa"
BJ = timezone(timedelta(hours=8))


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    path = _runs() / "recommend_eth_avg.json"
    defaults: dict[str, Any] = {
        "inst_id": INST_DEFAULT,
        "lever": 10.0,
        "bar": "1m",
        "add_pts": 10.0,
        "tp_pts": 5.0,
        "soft_tp": 3.5,
        "sl_pts": 20.0,
        "max_adds": 3,
        "max_hold_sec": 180 * 60,
        "cooldown_sec": 60.0,
        "poll_sec": 12.0,
        "seed_equity": 500.0,
        "max_margin_usdt": 500.0,
        "risk_frac": 0.03,
        "margin_cap_frac": 0.15,
        "daily_loss_frac": 0.06,
        "max_trades_day": 40,
        "m1": "either",
        "weekend_only": True,
        "maker_fee": 0.0002,
    }
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            params = raw.get("params") or {}
            best = raw.get("best") or {}
            live = raw.get("live_cfg") or {}
            defaults.update(params)
            if best.get("soft") is not None:
                defaults["soft_tp"] = float(best["soft"])
            if best.get("hold") is not None:
                defaults["max_hold_sec"] = float(best["hold"]) * 60.0
            if best.get("cool") is not None:
                defaults["cooldown_sec"] = float(best["cool"]) * 60.0
            defaults.update(live)
            if raw.get("inst_id"):
                defaults["inst_id"] = str(raw["inst_id"])
        except Exception:
            pass
    return defaults


def is_weekend_bj(now: Optional[datetime] = None) -> bool:
    """Beijing Saturday/Sunday only."""
    dt = now or datetime.now(BJ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BJ)
    else:
        dt = dt.astimezone(BJ)
    return dt.weekday() >= 5  # 5=Sat, 6=Sun


def m1_signal(candles: list[list[str]], *, mode: str = "either") -> str:
    """1m EMA/momentum either — no HTF filter (frequency first)."""
    if len(candles) < 20:
        return "flat"
    closes = [float(c[4]) for c in candles]
    ef, es = _ema(closes, 5), _ema(closes, 13)
    c0, c1, c2 = closes[-1], closes[-2], closes[-3]
    o0 = float(candles[-1][1])

    def want(side: str) -> bool:
        if mode == "ema":
            return (
                (ef[-1] >= es[-1] and c0 >= c1)
                if side == "buy"
                else (ef[-1] <= es[-1] and c0 <= c1)
            )
        if mode == "mom":
            return (
                (c0 > c1 > c2 or (c0 > o0 and c0 > c1))
                if side == "buy"
                else (c0 < c1 < c2 or (c0 < o0 and c0 < c1))
            )
        # either
        if side == "buy":
            return (ef[-1] >= es[-1] and c0 >= c1) or (c0 > c1 > c2)
        return (ef[-1] <= es[-1] and c0 <= c1) or (c0 < c1 < c2)

    buy_ok, sell_ok = want("buy"), want("sell")
    if buy_ok and not sell_ok:
        return "buy"
    if sell_ok and not buy_ok:
        return "sell"
    return "flat"


@dataclass
class SoftAvgLiveConfig:
    inst_id: str = INST_DEFAULT
    td_mode: str = "cross"
    lever: float = 10.0
    bar: str = "1m"
    add_pts: float = 10.0
    tp_pts: float = 5.0
    soft_tp: float = 3.5
    sl_pts: float = 20.0
    max_adds: int = 3
    max_hold_sec: float = 180 * 60
    cooldown_sec: float = 60.0
    poll_sec: float = 12.0
    dry_run: bool = False
    seed_equity: float = 500.0
    max_margin_usdt: float = 500.0
    risk_frac: float = 0.008
    margin_cap_frac: float = 0.12
    daily_loss_frac: float = 0.06
    max_trades_day: int = 40
    m1: str = "either"
    weekend_only: bool = True
    maker_fee: float = 0.0002


@dataclass
class SoftAvgLiveState:
    day_key: str = ""
    day_start_eq: float = 0.0
    day_trades: int = 0
    halted_until: float = 0.0
    halt_reason: str = ""
    cool_until: float = 0.0
    last_side: str = ""
    last_cl_ord_id: str = ""
    last_action: str = "init"
    entry_ts: float = 0.0
    side: str = ""  # buy|sell while in round
    layer_entries: list[float] = field(default_factory=list)
    layer_sz: float = 0.0
    adds_done: int = 0


class LiveEthSoftAvgTrader:
    def __init__(self, client: OkxClient, cfg: SoftAvgLiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = SoftAvgLiveState()
        self.ct_val = 0.1
        self.min_sz = 1.0
        self.tick_sz = 0.01
        self._load_state()

    def _state_path(self) -> Path:
        name = (
            "live_eth_soft_avg_dry_state.json"
            if self.cfg.dry_run
            else "live_eth_soft_avg_state.json"
        )
        return _runs() / name

    def _latest_path(self) -> Path:
        name = (
            "live_eth_soft_avg_dry_latest.json"
            if self.cfg.dry_run
            else "live_eth_soft_avg_latest.json"
        )
        return _runs() / name

    def _load_state(self) -> None:
        p = self._state_path()
        if not p.exists():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            self.state.day_key = str(raw.get("day_key") or "")
            self.state.day_start_eq = float(raw.get("day_start_eq") or 0)
            self.state.day_trades = int(raw.get("day_trades") or 0)
            self.state.halted_until = float(raw.get("halted_until") or 0)
            self.state.halt_reason = str(raw.get("halt_reason") or "")
            self.state.cool_until = float(raw.get("cool_until") or 0)
            self.state.last_side = str(raw.get("last_side") or "")
            self.state.last_cl_ord_id = str(raw.get("last_cl_ord_id") or "")
            self.state.entry_ts = float(raw.get("entry_ts") or 0)
            self.state.side = str(raw.get("side") or "")
            self.state.layer_entries = [float(x) for x in (raw.get("layer_entries") or [])]
            self.state.layer_sz = float(raw.get("layer_sz") or 0)
            self.state.adds_done = int(raw.get("adds_done") or 0)
        except Exception as e:
            log.warning("load state: %s", e)

    def _save_state(self) -> None:
        payload = {
            "day_key": self.state.day_key,
            "day_start_eq": self.state.day_start_eq,
            "day_trades": self.state.day_trades,
            "halted_until": self.state.halted_until,
            "halt_reason": self.state.halt_reason,
            "cool_until": self.state.cool_until,
            "last_side": self.state.last_side,
            "last_cl_ord_id": self.state.last_cl_ord_id,
            "entry_ts": self.state.entry_ts,
            "side": self.state.side,
            "layer_entries": self.state.layer_entries,
            "layer_sz": self.state.layer_sz,
            "adds_done": self.state.adds_done,
            "updated_at": time.time(),
        }
        self._state_path().write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _commit(self, out: dict[str, Any]) -> None:
        out["updated_at"] = time.time()
        out["weekend_bj"] = is_weekend_bj()
        self._latest_path().write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._save_state()

    def _equity(self) -> float:
        try:
            bal = self.client.get_balance("USDT")
            for d in bal.get("data") or []:
                te = d.get("totalEq")
                if te is not None and float(te) > 0:
                    return float(te)
                for det in d.get("details") or []:
                    if det.get("ccy") == "USDT":
                        return float(det.get("eq") or det.get("availBal") or 0)
        except Exception as e:
            log.warning("equity: %s", e)
        return 0.0

    def _sizing_equity(self, eq: float) -> float:
        """Cap sizing to configured 500U book even if wallet grows."""
        cap = float(self.cfg.max_margin_usdt or self.cfg.seed_equity or 500.0) or 500.0
        # Dust / empty (<20U): dry-run uses seed; live entries blocked separately.
        if eq < 20.0:
            return cap if self.cfg.dry_run else max(eq, 0.0)
        return min(eq, cap)

    def _refresh_instrument(self) -> None:
        try:
            inst = self.client.get_instrument(self.cfg.inst_id)
            self.ct_val = float(inst.get("ctVal") or 0.1)
            self.min_sz = float(inst.get("minSz") or 1)
            self.tick_sz = float(inst.get("tickSz") or 0.01)
        except Exception as e:
            log.warning("instrument: %s", e)

    def preflight(self) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []
        self._refresh_instrument()
        cfg = self.client.get_account_config()
        row = (cfg.get("data") or [{}])[0]
        pos_mode = str(row.get("posMode") or "")
        ok = pos_mode == "long_short_mode"
        checks.append({"name": "posMode", "ok": ok, "detail": pos_mode})
        if not ok:
            raise RuntimeError("need hedge mode long_short_mode")
        for ps in ("long", "short"):
            self.client.set_leverage(
                {
                    "instId": self.cfg.inst_id,
                    "lever": str(self.cfg.lever),
                    "mgnMode": self.cfg.td_mode,
                    "posSide": ps,
                }
            )
        checks.append({"name": "set_leverage", "ok": True, "detail": self.cfg.lever})
        eq = self._equity()
        checks.append(
            {
                "name": "equity",
                "ok": eq >= 20,
                "detail": eq,
                "note": "need funded trading account (~500U target)",
            }
        )
        checks.append(
            {
                "name": "weekend_bj",
                "ok": is_weekend_bj() or not self.cfg.weekend_only,
                "detail": datetime.now(BJ).isoformat(),
            }
        )
        log.info("preflight %s", checks)
        path = _runs() / "live_eth_soft_avg_preflight.json"
        path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
        return checks

    def _positions(self) -> tuple[float, float, float, float]:
        """Return long_sz, short_sz, long_avg, short_avg."""
        long_sz = short_sz = 0.0
        long_avg = short_avg = 0.0
        try:
            data = self.client.get_positions(self.cfg.inst_id)
            for p in data.get("data") or []:
                qty = abs(float(p.get("pos") or 0))
                if qty <= 0:
                    continue
                avg = float(p.get("avgPx") or 0)
                ps = str(p.get("posSide") or "")
                if ps == "long" or (ps == "net" and float(p.get("pos") or 0) > 0):
                    long_sz, long_avg = qty, avg
                elif ps == "short" or (ps == "net" and float(p.get("pos") or 0) < 0):
                    short_sz, short_avg = qty, avg
        except Exception as e:
            log.warning("positions: %s", e)
        return long_sz, short_sz, long_avg, short_avg

    def _day_guard(self, eq: float) -> Optional[str]:
        now = datetime.now(BJ)
        key = now.strftime("%Y-%m-%d")
        if self.state.day_key != key:
            self.state.day_key = key
            self.state.day_start_eq = eq if eq > 0 else float(self.cfg.seed_equity)
            self.state.day_trades = 0
            self.state.halt_reason = ""
            if self.state.halted_until < time.time():
                self.state.halted_until = 0.0
        if self.state.halted_until > time.time():
            return self.state.halt_reason or "halted"
        if self.state.day_trades >= int(self.cfg.max_trades_day):
            return f"max_trades_day={self.cfg.max_trades_day}"
        start = self.state.day_start_eq or eq
        if start > 1 and eq > 0 and eq < start * (1.0 - float(self.cfg.daily_loss_frac)):
            tomorrow = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            self.state.halted_until = tomorrow.timestamp()
            self.state.halt_reason = f"daily_loss_circuit eq={eq:.2f} start={start:.2f}"
            log.warning("%s", self.state.halt_reason)
            return self.state.halt_reason
        return None

    def _round_px(self, px: float) -> float:
        tick = self.tick_sz or 0.01
        return round(round(px / tick) * tick, 8)

    def _attach_algo(self, tp: float, sl: float) -> list[dict[str, str]]:
        return [
            {
                "tpTriggerPx": str(self._round_px(tp)),
                "tpOrdPx": "-1",
                "tpTriggerPxType": "last",
                "slTriggerPx": str(self._round_px(sl)),
                "slOrdPx": "-1",
                "slTriggerPxType": "last",
            }
        ]

    def _layer_size(self, equity: float, last: float) -> int:
        sl_span = float(self.cfg.add_pts) * int(self.cfg.max_adds) + float(self.cfg.sl_pts)
        floor = max(1, int(self.min_sz or 1))
        raw = int(
            size_contracts(
                equity=max(float(equity), 50.0),
                last=last,
                sl_pts=sl_span,
                risk_frac=float(self.cfg.risk_frac),
                lever=float(self.cfg.lever),
                ct_val=self.ct_val if self.ct_val > 0 else 0.1,
                min_sz=float(floor),
                margin_cap_frac=float(self.cfg.margin_cap_frac),
            )
        )
        return max(floor, raw)

    def _close_all(self, long_sz: float, short_sz: float) -> bool:
        if self.cfg.dry_run:
            log.info("[dry] close_all long=%s short=%s", long_sz, short_sz)
            return True
        ok = True
        try:
            if long_sz > 0:
                self.client.close_position(
                    self.cfg.inst_id, mgn_mode=self.cfg.td_mode, pos_side="long"
                )
            if short_sz > 0:
                self.client.close_position(
                    self.cfg.inst_id, mgn_mode=self.cfg.td_mode, pos_side="short"
                )
        except Exception as e:
            log.error("close_all: %s", e)
            ok = False
        return ok

    def _reset_round(self) -> None:
        self.state.entry_ts = 0.0
        self.state.side = ""
        self.state.layer_entries = []
        self.state.layer_sz = 0.0
        self.state.adds_done = 0

    def _place_layer(
        self,
        side: str,
        last: float,
        sz: int,
        *,
        is_add: bool,
    ) -> tuple[bool, dict[str, Any]]:
        pos_side = "long" if side == "buy" else "short"
        tp_pts = float(self.cfg.soft_tp or self.cfg.tp_pts)
        # Wide protective SL until book full; full-book avg SL managed in tick
        wide = float(self.cfg.add_pts) * int(self.cfg.max_adds) + float(self.cfg.sl_pts)
        if side == "buy":
            tp = last + tp_pts
            sl = last - wide
        else:
            tp = last - tp_pts
            sl = last + wide
        # Prefer maker-ish limit at last; fallback aggressive
        px = self._round_px(last)
        cid = f"{PREFIX}{'a' if is_add else 'e'}{side[0]}{int(time.time())}"[:32]
        body = {
            "instId": self.cfg.inst_id,
            "tdMode": self.cfg.td_mode,
            "side": side,
            "posSide": pos_side,
            "ordType": "limit",
            "px": str(px),
            "sz": str(int(sz)),
            "clOrdId": cid,
            "attachAlgoOrds": self._attach_algo(tp, sl),
        }
        if self.cfg.dry_run:
            log.info(
                "[dry] %s %s sz=%s px=%s tp=%s sl=%s",
                "add" if is_add else "enter",
                side,
                sz,
                px,
                tp,
                sl,
            )
            return True, {"body": body, "tp": tp, "sl": sl, "clOrdId": cid}
        try:
            self.client.place_order(body)
            return True, {"body": body, "tp": tp, "sl": sl, "clOrdId": cid}
        except Exception as e:
            log.error("place_order: %s", e)
            return False, {"error": str(e)[:200], "body": body}

    def tick(self) -> dict[str, Any]:
        self._refresh_instrument()
        eq_raw = self._equity()
        eq = self._sizing_equity(eq_raw)
        halt = self._day_guard(eq_raw if eq_raw > 0 else eq)
        now = time.time()
        weekend = is_weekend_bj()

        rows = ensure_candles(
            self.cfg.inst_id, self.cfg.bar, limit=120
        )
        rows = closed_candles_only(rows, self.cfg.bar)
        last = float(rows[-1][4]) if rows else 0.0
        try:
            tk = self.client.get_ticker(self.cfg.inst_id)
            last = float((tk.get("data") or [{}])[0].get("last") or last)
        except Exception:
            pass

        long_sz, short_sz, long_avg, short_avg = self._positions()
        in_pos = long_sz > 0 or short_sz > 0
        if not in_pos and self.state.entry_ts > 0:
            # round closed externally (TP hit)
            self.state.cool_until = max(self.state.cool_until, now + float(self.cfg.cooldown_sec))
            self._reset_round()

        side_open = ""
        pos_sz = 0.0
        avg_px = 0.0
        if long_sz > 0:
            side_open, pos_sz, avg_px = "buy", long_sz, long_avg
        elif short_sz > 0:
            side_open, pos_sz, avg_px = "sell", short_sz, short_avg

        layer_sz = int(self.state.layer_sz) or self._layer_size(eq, last or 1)
        max_lots = 1 + int(self.cfg.max_adds)
        est_lots = (
            int(round(pos_sz / layer_sz)) if layer_sz > 0 and pos_sz > 0 else 0
        )

        base_out: dict[str, Any] = {
            "inst_id": self.cfg.inst_id,
            "last": last,
            "equity_raw": round(eq_raw, 4),
            "equity_size": round(eq, 2),
            "layer_sz": layer_sz,
            "day_trades": self.state.day_trades,
            "max_trades_day": self.cfg.max_trades_day,
            "long_sz": long_sz,
            "short_sz": short_sz,
            "est_lots": est_lots,
            "adds_done": self.state.adds_done,
            "cool_remaining": max(0, round(self.state.cool_until - now, 1)),
            "dry_run": self.cfg.dry_run,
            "weekend_only": self.cfg.weekend_only,
            "soft_tp": self.cfg.soft_tp,
            "lever": self.cfg.lever,
        }

        # Outside weekend: flatten and idle
        if self.cfg.weekend_only and not weekend:
            if in_pos:
                closed = self._close_all(long_sz, short_sz)
                if closed:
                    self._reset_round()
                    self.state.cool_until = now + float(self.cfg.cooldown_sec)
                out = {
                    **base_out,
                    "action": "weekend_flatten",
                    "reason": "outside_weekend_bj",
                    "closed": closed,
                }
                self.state.last_action = "weekend_flatten"
                self._commit(out)
                return out
            out = {**base_out, "action": "idle", "reason": "weekday_skip"}
            self.state.last_action = "idle"
            self._commit(out)
            return out

        if len(rows) < 40:
            out = {**base_out, "action": "wait", "reason": "not_enough_candles"}
            self._commit(out)
            return out

        if halt:
            if in_pos:
                self._close_all(long_sz, short_sz)
                self._reset_round()
            out = {**base_out, "action": "halt", "reason": halt}
            self.state.last_action = "halt"
            self._commit(out)
            return out

        # Funded account required for live entries
        if not self.cfg.dry_run and eq_raw < 20:
            out = {
                **base_out,
                "action": "wait_funds",
                "reason": f"equity_raw={eq_raw:.4f} need>=20 (target 500U)",
            }
            self.state.last_action = "wait_funds"
            self._commit(out)
            return out

        # Manage open round: time stop + equal-size adds
        if in_pos and side_open:
            if not self.state.side:
                self.state.side = side_open
                self.state.entry_ts = self.state.entry_ts or now
                if not self.state.layer_entries and avg_px > 0:
                    self.state.layer_entries = [avg_px]
                    self.state.layer_sz = float(layer_sz)

            held = (now - self.state.entry_ts) if self.state.entry_ts > 0 else 0.0
            max_hold = float(self.cfg.max_hold_sec)

            if held >= max_hold:
                closed = self._close_all(long_sz, short_sz)
                if closed:
                    self._reset_round()
                    self.state.cool_until = now + float(self.cfg.cooldown_sec)
                out = {
                    **base_out,
                    "action": "time_exit",
                    "reason": f"max_hold={max_hold:.0f}s held={held:.0f}s",
                    "held_sec": round(held, 1),
                }
                self.state.last_action = "time_exit"
                self._commit(out)
                return out

            # Full-book avg SL (software monitor; attachAlgo already has wide SL)
            if est_lots >= max_lots and avg_px > 0:
                if side_open == "buy" and last <= avg_px - float(self.cfg.sl_pts):
                    closed = self._close_all(long_sz, short_sz)
                    if closed:
                        self._reset_round()
                        self.state.cool_until = now + float(self.cfg.cooldown_sec)
                    out = {
                        **base_out,
                        "action": "avg_sl",
                        "reason": f"avg={avg_px} last={last}",
                    }
                    self.state.last_action = "avg_sl"
                    self._commit(out)
                    return out
                if side_open == "sell" and last >= avg_px + float(self.cfg.sl_pts):
                    closed = self._close_all(long_sz, short_sz)
                    if closed:
                        self._reset_round()
                        self.state.cool_until = now + float(self.cfg.cooldown_sec)
                    out = {
                        **base_out,
                        "action": "avg_sl",
                        "reason": f"avg={avg_px} last={last}",
                    }
                    self.state.last_action = "avg_sl"
                    self._commit(out)
                    return out

            # Equal-size add on adverse ADD_PTS
            if est_lots < max_lots and self.state.layer_entries:
                extreme = (
                    min(self.state.layer_entries)
                    if side_open == "buy"
                    else max(self.state.layer_entries)
                )
                need = (
                    extreme - float(self.cfg.add_pts)
                    if side_open == "buy"
                    else extreme + float(self.cfg.add_pts)
                )
                hit = last <= need if side_open == "buy" else last >= need
                if hit:
                    ok, meta = self._place_layer(
                        side_open, last, layer_sz, is_add=True
                    )
                    if ok:
                        self.state.layer_entries.append(float(last))
                        self.state.adds_done += 1
                        self.state.layer_sz = float(layer_sz)
                        out = {
                            **base_out,
                            "action": "add",
                            "reason": f"adverse_to_{need}",
                            "order": meta,
                            "held_sec": round(held, 1),
                        }
                        self.state.last_action = "add"
                        self._commit(out)
                        return out

            out = {
                **base_out,
                "action": "hold",
                "reason": "position_open_wait_tp_sl",
                "held_sec": round(held, 1),
                "avg_px": avg_px,
                "max_hold_sec": max_hold,
            }
            self.state.last_action = "hold"
            self._commit(out)
            return out

        if now < self.state.cool_until:
            out = {
                **base_out,
                "action": "cooldown",
                "reason": f"cool {self.state.cool_until - now:.0f}s",
            }
            self.state.last_action = "cooldown"
            self._commit(out)
            return out

        side = m1_signal(rows, mode=str(self.cfg.m1 or "either"))
        if side == "flat":
            out = {**base_out, "action": "flat", "reason": "no_m1_either"}
            self.state.last_action = "flat"
            self._commit(out)
            return out

        sz = self._layer_size(eq, last)
        ok, meta = self._place_layer(side, last, sz, is_add=False)
        if not ok:
            out = {**base_out, "action": "error", "reason": meta.get("error"), "order": meta}
            self._commit(out)
            return out

        if not self.cfg.dry_run:
            self.state.day_trades += 1
        self.state.cool_until = now + float(self.cfg.cooldown_sec)
        self.state.last_side = side
        self.state.last_cl_ord_id = str(meta.get("clOrdId") or "")
        self.state.entry_ts = now
        self.state.side = side
        self.state.layer_entries = [float(last)]
        self.state.layer_sz = float(sz)
        self.state.adds_done = 0
        self.state.last_action = "enter"

        out = {
            **base_out,
            "action": "enter",
            "reason": f"m1_{self.cfg.m1}",
            "order": meta,
            "day_trades": self.state.day_trades,
        }
        self._commit(out)
        log.info(
            "enter %s sz=%s soft_tp=%s day=%s/%s",
            side,
            sz,
            self.cfg.soft_tp,
            self.state.day_trades,
            self.cfg.max_trades_day,
        )
        return out

    def run_forever(self, stop_flag: Optional[Callable[[], bool]] = None) -> None:
        while True:
            if stop_flag and stop_flag():
                break
            try:
                self.tick()
            except Exception as e:
                log.exception("tick error: %s", e)
            time.sleep(float(self.cfg.poll_sec))


def config_from_recommend(**overrides: Any) -> SoftAvgLiveConfig:
    rec = _load_recommend()
    cfg = SoftAvgLiveConfig(
        inst_id=str(rec.get("inst_id") or os.getenv("INST_ID") or INST_DEFAULT),
        lever=float(rec.get("lever") or 10),
        bar=str(rec.get("bar") or "1m"),
        add_pts=float(rec.get("add_pts") or 10),
        tp_pts=float(rec.get("tp_pts") or 5),
        soft_tp=float(rec.get("soft_tp") or 3.5),
        sl_pts=float(rec.get("sl_pts") or 20),
        max_adds=int(rec.get("max_adds") or 3),
        max_hold_sec=float(rec.get("max_hold_sec") or 180 * 60),
        cooldown_sec=float(rec.get("cooldown_sec") or 60),
        poll_sec=float(rec.get("poll_sec") or 12),
        seed_equity=float(rec.get("seed_equity") or 500),
        max_margin_usdt=float(rec.get("max_margin_usdt") or 500),
        risk_frac=float(rec.get("risk_frac") or 0.008),
        margin_cap_frac=float(min(float(rec.get("margin_cap_frac") or 0.12), 0.20)),
        daily_loss_frac=float(rec.get("daily_loss_frac") or 0.06),
        max_trades_day=int(min(int(rec.get("max_trades_day") or 40), 60)),
        m1=str(rec.get("m1") or "either"),
        weekend_only=bool(rec.get("weekend_only", True)),
        maker_fee=float(rec.get("maker_fee") or 0.0002),
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    return cfg
