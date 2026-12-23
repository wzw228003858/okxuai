"""Live XAU directional scalp — look short TF, take a bite, run. No martingale."""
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
from .xau_scalp import detect_scalp, fee_floor_tp, signal_to_dict, size_contracts

log = logging.getLogger("okxuai.live_xau_scalp")

INST_DEFAULT = "XAU-USDT-SWAP"
PREFIX = "xs"
BJ = timezone(timedelta(hours=8))


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    path = _runs() / "recommend_xau_scalp.json"
    defaults: dict[str, Any] = {
        "lever": 10.0,
        "bar": "1m",
        "ema_fast": 8,
        "ema_slow": 21,
        "pullback_atr_frac": 0.30,
        "take_profit": 2.8,
        "sl_atr_mult": 0.55,
        "maker_fee": 0.0002,
        "risk_frac": 0.006,
        "margin_cap_frac": 0.18,
        "daily_loss_frac": 0.04,
        "max_trades_day": 18,
        "min_trades_target": 10,
        "cooldown_sec": 720,
        "poll_sec": 15.0,
        "seed_equity": 242.0,
        "pullback_only": True,
        "min_strength": 0.45,
        "max_hold_sec": 180,
    }
    if path.exists():
        try:
            defaults.update(json.loads(path.read_text(encoding="utf-8")).get("params") or {})
        except Exception:
            pass
    return defaults


@dataclass
class ScalpLiveConfig:
    inst_id: str = INST_DEFAULT
    td_mode: str = "cross"
    lever: float = 10.0
    bar: str = "1m"
    ema_fast: int = 8
    ema_slow: int = 21
    pullback_atr_frac: float = 0.30
    take_profit: float = 2.8
    sl_atr_mult: float = 0.55
    maker_fee: float = 0.0002
    risk_frac: float = 0.006
    margin_cap_frac: float = 0.18
    daily_loss_frac: float = 0.04
    max_trades_day: int = 18
    cooldown_sec: float = 720.0
    poll_sec: float = 15.0
    dry_run: bool = False
    seed_equity: float = 242.0
    pullback_only: bool = True
    min_strength: float = 0.45
    max_hold_sec: float = 180.0


@dataclass
class ScalpLiveState:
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


class LiveXauScalpTrader:
    def __init__(self, client: OkxClient, cfg: ScalpLiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = ScalpLiveState()
        self.ct_val = 0.001
        self.min_sz = 1.0
        self.tick_sz = 0.1
        self._load_state()

    def _state_path(self) -> Path:
        name = "live_xau_scalp_dry_state.json" if self.cfg.dry_run else "live_xau_scalp_state.json"
        return _runs() / name

    def _latest_path(self) -> Path:
        name = "live_xau_scalp_dry_latest.json" if self.cfg.dry_run else "live_xau_scalp_latest.json"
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
            "updated_at": time.time(),
        }
        self._state_path().write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _commit(self, out: dict[str, Any]) -> None:
        out["updated_at"] = time.time()
        self._latest_path().write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._save_state()

    def _equity(self) -> float:
        try:
            bal = self.client.get_balance("USDT")
            for d in bal.get("data") or []:
                te = d.get("totalEq")
                if te is not None:
                    return float(te)
                for det in d.get("details") or []:
                    if det.get("ccy") == "USDT":
                        return float(det.get("eq") or det.get("availBal") or 0)
        except Exception as e:
            log.warning("equity: %s", e)
        return float(self.cfg.seed_equity)

    def _refresh_instrument(self) -> None:
        try:
            inst = self.client.get_instrument(self.cfg.inst_id)
            self.ct_val = float(inst.get("ctVal") or 0.001)
            self.min_sz = float(inst.get("minSz") or 1)
            self.tick_sz = float(inst.get("tickSz") or 0.1)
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
        checks.append({"name": "equity", "ok": eq > 0, "detail": eq})
        log.info("preflight %s", checks)
        return checks

    def _positions(self) -> tuple[float, float]:
        long_sz = short_sz = 0.0
        try:
            data = self.client.get_positions(self.cfg.inst_id)
            for p in data.get("data") or []:
                qty = abs(float(p.get("pos") or 0))
                if qty <= 0:
                    continue
                ps = str(p.get("posSide") or "")
                if ps == "long" or (ps == "net" and float(p.get("pos") or 0) > 0):
                    long_sz = qty
                elif ps == "short" or (ps == "net" and float(p.get("pos") or 0) < 0):
                    short_sz = qty
        except Exception as e:
            log.warning("positions: %s", e)
        return long_sz, short_sz

    def _day_guard(self, eq: float) -> Optional[str]:
        now = datetime.now(BJ)
        key = now.strftime("%Y-%m-%d")
        if self.state.day_key != key:
            self.state.day_key = key
            self.state.day_start_eq = eq
            self.state.day_trades = 0
            self.state.halt_reason = ""
            if self.state.halted_until < time.time():
                self.state.halted_until = 0.0
        if self.state.halted_until > time.time():
            return self.state.halt_reason or "halted"
        if self.state.day_trades >= int(self.cfg.max_trades_day):
            return f"max_trades_day={self.cfg.max_trades_day}"
        start = self.state.day_start_eq or eq
        if start > 0 and eq < start * (1.0 - float(self.cfg.daily_loss_frac)):
            tomorrow = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            self.state.halted_until = tomorrow.timestamp()
            self.state.halt_reason = f"daily_loss_circuit eq={eq:.2f} start={start:.2f}"
            log.warning("%s", self.state.halt_reason)
            return self.state.halt_reason
        return None

    def _attach_algo(self, tp: float, sl: float) -> list[dict[str, str]]:
        return [
            {
                "tpTriggerPx": str(tp),
                "tpOrdPx": "-1",
                "tpTriggerPxType": "last",
                "slTriggerPx": str(sl),
                "slOrdPx": "-1",
                "slTriggerPxType": "last",
            }
        ]

    def tick(self) -> dict[str, Any]:
        self._refresh_instrument()
        eq = self._equity()
        halt = self._day_guard(eq)
        now = time.time()

        rows = ensure_candles(
            self.cfg.inst_id, self.cfg.bar, limit=max(120, self.cfg.ema_slow + 40)
        )
        rows = closed_candles_only(rows, self.cfg.bar)
        if len(rows) < 40:
            out = {"action": "wait", "reason": "not_enough_candles", "n": len(rows)}
            self._commit(out)
            return out

        last = float(rows[-1][4])
        close = last
        try:
            tk = self.client.get_ticker(self.cfg.inst_id)
            last = float((tk.get("data") or [{}])[0].get("last") or last)
        except Exception:
            pass

        # if tip candles are stale vs ticker, do not scalp on mismatched EMAs
        tip_gap = abs(last - close)
        atr_probe = 5.0
        if len(rows) >= 16:
            from .xau_scalp import _atr

            atr_probe = _atr(rows, 14)

        sig = detect_scalp(
            rows,
            last=close if tip_gap > max(atr_probe * 1.5, 6.0) else last,
            ema_fast_n=int(self.cfg.ema_fast),
            ema_slow_n=int(self.cfg.ema_slow),
            pullback_atr_frac=float(self.cfg.pullback_atr_frac),
            take_profit=float(self.cfg.take_profit),
            sl_atr_mult=float(self.cfg.sl_atr_mult),
            maker_fee=float(self.cfg.maker_fee),
            trade_fee=0.0005,
            tick=self.tick_sz,
            pullback_only=bool(getattr(self.cfg, "pullback_only", True)),
            min_strength=float(getattr(self.cfg, "min_strength", 0.70)),
            slip_pad=1.2,
        )
        sl_pts = abs(sig.entry - sig.sl)
        sz = size_contracts(
            equity=eq,
            last=last,
            sl_pts=sl_pts,
            risk_frac=float(self.cfg.risk_frac),
            lever=float(self.cfg.lever),
            ct_val=self.ct_val,
            min_sz=self.min_sz,
            margin_cap_frac=float(self.cfg.margin_cap_frac),
        )

        long_sz, short_sz = self._positions()
        in_pos = long_sz > 0 or short_sz > 0
        if not in_pos and self.state.entry_ts > 0:
            self.state.entry_ts = 0.0
        fee_floor = fee_floor_tp(last, maker_fee=float(self.cfg.maker_fee))

        base_out: dict[str, Any] = {
            "last": last,
            "close": close,
            "tip_gap": round(tip_gap, 2),
            "equity": round(eq, 2),
            "signal": signal_to_dict(sig),
            "sz": sz,
            "fee_floor_tp": fee_floor,
            "day_trades": self.state.day_trades,
            "max_trades_day": self.cfg.max_trades_day,
            "long_sz": long_sz,
            "short_sz": short_sz,
            "cool_remaining": max(0, round(self.state.cool_until - now, 1)),
            "dry_run": self.cfg.dry_run,
            "bar": self.cfg.bar,
        }

        if tip_gap > max(atr_probe * 1.5, 6.0):
            out = {
                **base_out,
                "action": "wait",
                "reason": f"stale_tip_gap={tip_gap:.1f}",
            }
            self.state.last_action = "wait_stale"
            self._commit(out)
            log.info("tick wait stale_tip_gap=%.1f", tip_gap)
            return out

        if halt:
            out = {**base_out, "action": "halt", "reason": halt}
            self.state.last_action = "halt"
            self._commit(out)
            log.info("tick halt %s", halt)
            return out

        if in_pos:
            held = (now - self.state.entry_ts) if self.state.entry_ts > 0 else 0.0
            max_hold = float(getattr(self.cfg, "max_hold_sec", 180) or 180)
            if self.state.entry_ts > 0 and held >= max_hold:
                # time stop — don't sit through a wrong-direction grind
                closed = False
                if self.cfg.dry_run:
                    log.info("[dry] time_exit held=%.0fs long=%s short=%s", held, long_sz, short_sz)
                    closed = True
                else:
                    try:
                        if long_sz > 0:
                            self.client.close_position(
                                self.cfg.inst_id, mgn_mode=self.cfg.td_mode, pos_side="long"
                            )
                        if short_sz > 0:
                            self.client.close_position(
                                self.cfg.inst_id, mgn_mode=self.cfg.td_mode, pos_side="short"
                            )
                        closed = True
                    except Exception as e:
                        log.error("time_exit close: %s", e)
                if closed:
                    self.state.entry_ts = 0.0
                    self.state.cool_until = now + float(self.cfg.cooldown_sec)
                    out = {
                        **base_out,
                        "action": "time_exit",
                        "reason": f"max_hold={max_hold:.0f}s held={held:.0f}s",
                    }
                    self.state.last_action = "time_exit"
                    self._commit(out)
                    log.info("tick time_exit held=%.0fs", held)
                    return out
            out = {
                **base_out,
                "action": "hold",
                "reason": "position_open_wait_tp_sl",
                "held_sec": round(held, 1),
                "max_hold_sec": max_hold,
            }
            self.state.last_action = "hold"
            self._commit(out)
            log.info("tick hold long=%s short=%s held=%.0fs", long_sz, short_sz, held)
            return out

        if now < self.state.cool_until:
            out = {
                **base_out,
                "action": "cooldown",
                "reason": f"cool {self.state.cool_until - now:.0f}s",
            }
            self.state.last_action = "cooldown"
            self._commit(out)
            log.info("tick cooldown %.0fs left", self.state.cool_until - now)
            return out

        if sig.side == "flat":
            out = {**base_out, "action": "flat", "reason": sig.reason}
            self.state.last_action = "flat"
            self._commit(out)
            log.info("tick flat reason=%s last=%s", sig.reason, last)
            return out

        # one bite: market-ish aggressive limit at last
        pos_side = "long" if sig.side == "buy" else "short"
        cid = f"{PREFIX}{sig.side[0]}{int(now)}"[:32]
        body = {
            "instId": self.cfg.inst_id,
            "tdMode": self.cfg.td_mode,
            "side": sig.side,
            "posSide": pos_side,
            "ordType": "limit",
            "px": str(sig.entry),
            "sz": str(int(sz)),
            "clOrdId": cid,
            "attachAlgoOrds": self._attach_algo(sig.tp, sig.sl),
        }

        if self.cfg.dry_run:
            log.info(
                "[dry] scalp %s sz=%s entry=%s tp=%s sl=%s reason=%s",
                sig.side,
                sz,
                sig.entry,
                sig.tp,
                sig.sl,
                sig.reason,
            )
            placed = True
        else:
            placed = False
            try:
                self.client.place_order(body)
                placed = True
            except Exception as e:
                log.error("place_order: %s", e)
                out = {**base_out, "action": "error", "reason": str(e)[:200], "order": body}
                self._commit(out)
                return out

        if placed:
            if not self.cfg.dry_run:
                self.state.day_trades += 1
                self.state.cool_until = now + float(self.cfg.cooldown_sec)
                self.state.last_side = sig.side
                self.state.last_cl_ord_id = cid
                self.state.entry_ts = now
            else:
                self.state.entry_ts = now
            self.state.last_action = "enter"

        out = {
            **base_out,
            "action": "enter",
            "reason": sig.reason,
            "clOrdId": cid,
            "order": {
                "side": sig.side,
                "px": sig.entry,
                "sz": sz,
                "tp": sig.tp,
                "sl": sig.sl,
            },
            "day_trades": self.state.day_trades,
        }
        self._commit(out)
        log.info(
            "enter %s sz=%s tp=%s sl=%s day=%s/%s",
            sig.side,
            sz,
            sig.tp,
            sig.sl,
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


def config_from_recommend(**overrides: Any) -> ScalpLiveConfig:
    rec = _load_recommend()
    cfg = ScalpLiveConfig(
        lever=float(rec.get("lever") or 10),
        bar=str(rec.get("bar") or "1m"),
        ema_fast=int(rec.get("ema_fast") or 8),
        ema_slow=int(rec.get("ema_slow") or 21),
        pullback_atr_frac=float(rec.get("pullback_atr_frac") or 0.28),
        take_profit=float(rec.get("take_profit") or 5.5),
        sl_atr_mult=float(rec.get("sl_atr_mult") or 0.65),
        maker_fee=float(rec.get("maker_fee") or 0.0002),
        risk_frac=float(rec.get("risk_frac") or 0.006),
        margin_cap_frac=float(min(float(rec.get("margin_cap_frac") or 0.18), 0.40)),
        daily_loss_frac=float(rec.get("daily_loss_frac") or 0.04),
        max_trades_day=int(min(int(rec.get("max_trades_day") or 16), 30)),
        cooldown_sec=float(rec.get("cooldown_sec") or 900),
        poll_sec=float(rec.get("poll_sec") or 15),
        seed_equity=float(rec.get("seed_equity") or 242.0),
        pullback_only=bool(rec.get("pullback_only", True)),
        min_strength=float(rec.get("min_strength") or 0.70),
        max_hold_sec=float(rec.get("max_hold_sec") or 480),
        inst_id=str(rec.get("inst_id") or os.getenv("INST_ID") or INST_DEFAULT),
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    # hard: never martingale; keep day trade cap sane for 10–20 target
    cfg.max_trades_day = min(int(cfg.max_trades_day), 30)
    cfg.margin_cap_frac = min(float(cfg.margin_cap_frac), 0.40)
    cfg.max_hold_sec = min(float(cfg.max_hold_sec), 300.0)
    return cfg
