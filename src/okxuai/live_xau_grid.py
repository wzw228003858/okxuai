"""Live XAU dense grid + light martingale trader."""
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
from .paths import app_root
from .xau_grid import (
    base_contracts,
    build_band,
    effective_tp,
    intent_book,
)

log = logging.getLogger("okxuai.live_xau_grid")

INST_DEFAULT = "XAU-USDT-SWAP"
PREFIX = "xg"
BJ = timezone(timedelta(hours=8))


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    path = _runs() / "recommend_xau_grid.json"
    defaults: dict[str, Any] = {
        "lever": 10.0,
        "grid_num_side": 10,
        "lookback": 48,
        "band_atr_mult": 1.2,
        "band_pct": 0.004,
        "breakout_atr_mult": 1.8,
        "take_profit": 3.0,
        "maker_fee": 0.0002,
        "martingale_mult": 1.4,
        "max_layers": 4,
        "risk_frac": 0.012,
        "margin_cap_frac": 0.40,
        "daily_loss_frac": 0.04,
        "cooldown_sec": 180,
        "poll_sec": 15.0,
        "reanchor_sec": 300,
        "max_pending": 40,
    }
    if path.exists():
        try:
            defaults.update(json.loads(path.read_text(encoding="utf-8")).get("params") or {})
        except Exception:
            pass
    return defaults


@dataclass
class GridLiveConfig:
    inst_id: str = INST_DEFAULT
    td_mode: str = "cross"
    lever: float = 10.0
    grid_num_side: int = 10
    lookback: int = 48
    band_atr_mult: float = 1.2
    band_pct: float = 0.004
    breakout_atr_mult: float = 1.8
    take_profit: float = 3.0
    maker_fee: float = 0.0002
    martingale_mult: float = 1.4
    max_layers: int = 4
    risk_frac: float = 0.012
    margin_cap_frac: float = 0.40
    daily_loss_frac: float = 0.04
    cooldown_sec: float = 180.0
    poll_sec: float = 15.0
    reanchor_sec: float = 300.0
    max_pending: int = 40
    dry_run: bool = False
    seed_equity: float = 242.0


@dataclass
class GridLiveState:
    day_key: str = ""
    day_start_eq: float = 0.0
    halted_until: float = 0.0
    halt_reason: str = ""
    last_anchor_ts: float = 0.0
    cool_until: dict[str, float] = field(default_factory=dict)
    last_action: str = "init"


class LiveXauGridTrader:
    def __init__(self, client: OkxClient, cfg: GridLiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = GridLiveState()
        self.ct_val = 0.001
        self.min_sz = 1.0
        self.tick_sz = 0.1
        self._load_state()

    def _state_path(self) -> Path:
        return _runs() / "live_xau_grid_state.json"

    def _latest_path(self) -> Path:
        return _runs() / "live_xau_grid_latest.json"

    def _load_state(self) -> None:
        p = self._state_path()
        if not p.exists():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            self.state.day_key = str(raw.get("day_key") or "")
            self.state.day_start_eq = float(raw.get("day_start_eq") or 0)
            self.state.halted_until = float(raw.get("halted_until") or 0)
            self.state.halt_reason = str(raw.get("halt_reason") or "")
            cool = raw.get("cool_until") or {}
            if isinstance(cool, dict):
                self.state.cool_until = {str(k): float(v) for k, v in cool.items()}
        except Exception as e:
            log.warning("load state: %s", e)

    def _save_state(self) -> None:
        payload = {
            "day_key": self.state.day_key,
            "day_start_eq": self.state.day_start_eq,
            "halted_until": self.state.halted_until,
            "halt_reason": self.state.halt_reason,
            "cool_until": self.state.cool_until,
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
        try:
            cfg = self.client.get_account_config()
            row = (cfg.get("data") or [{}])[0]
            pos_mode = str(row.get("posMode") or "")
            ok = pos_mode == "long_short_mode"
            checks.append({"name": "posMode", "ok": ok, "detail": pos_mode})
            if not ok:
                raise RuntimeError("need hedge mode long_short_mode")
        except Exception as e:
            checks.append({"name": "posMode", "ok": False, "detail": str(e)[:200]})
            raise
        try:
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
        except Exception as e:
            checks.append({"name": "set_leverage", "ok": False, "detail": str(e)[:200]})
        eq = self._equity()
        checks.append({"name": "equity", "ok": eq > 0, "detail": eq})
        log.info("preflight %s", checks)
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
                ps = str(p.get("posSide") or "")
                avg = float(p.get("avgPx") or 0)
                if ps == "long" or (ps == "net" and float(p.get("pos") or 0) > 0):
                    long_sz = qty
                    long_avg = avg
                elif ps == "short" or (ps == "net" and float(p.get("pos") or 0) < 0):
                    short_sz = qty
                    short_avg = avg
        except Exception as e:
            log.warning("positions: %s", e)
        return long_sz, short_sz, long_avg, short_avg

    def _pending(self) -> list[dict[str, Any]]:
        try:
            data = self.client.get_orders_pending(inst_type="SWAP", inst_id=self.cfg.inst_id)
            rows = data.get("data") or []
            return [o for o in rows if str(o.get("clOrdId") or "").startswith(PREFIX)]
        except Exception as e:
            log.warning("pending: %s", e)
            return []

    def _cancel(self, orders: list[dict[str, Any]]) -> int:
        if not orders:
            return 0
        if self.cfg.dry_run:
            log.info("[dry] cancel %d", len(orders))
            return len(orders)
        n = 0
        for i in range(0, len(orders), 20):
            chunk = orders[i : i + 20]
            body = [
                {"instId": self.cfg.inst_id, "ordId": o["ordId"]}
                for o in chunk
                if o.get("ordId")
            ]
            if not body:
                continue
            try:
                self.client.cancel_batch(body)
                n += len(body)
            except Exception as e:
                log.warning("cancel_batch: %s", e)
        return n

    def _attach_tp(self, side: str, tp: float) -> list[dict[str, str]]:
        return [
            {
                "tpTriggerPx": str(tp),
                "tpOrdPx": "-1",
                "tpTriggerPxType": "last",
            }
        ]

    def _day_guard(self, eq: float) -> Optional[str]:
        now = datetime.now(BJ)
        key = now.strftime("%Y-%m-%d")
        if self.state.day_key != key:
            self.state.day_key = key
            self.state.day_start_eq = eq
            self.state.halt_reason = ""
            if self.state.halted_until < time.time():
                self.state.halted_until = 0.0
        if self.state.halted_until > time.time():
            return self.state.halt_reason or "halted"
        start = self.state.day_start_eq or eq
        if start > 0 and eq < start * (1.0 - float(self.cfg.daily_loss_frac)):
            # halt until next BJ midnight
            tomorrow = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            self.state.halted_until = tomorrow.timestamp()
            self.state.halt_reason = (
                f"daily_loss_circuit eq={eq:.2f} start={start:.2f}"
            )
            log.warning("%s", self.state.halt_reason)
            return self.state.halt_reason
        return None

    def tick(self) -> dict[str, Any]:
        self._refresh_instrument()
        eq = self._equity()
        halt = self._day_guard(eq)
        rows = ensure_candles(self.cfg.inst_id, "1H", limit=max(120, self.cfg.lookback + 20))
        if len(rows) < 20:
            out = {"action": "wait", "reason": "not_enough_candles", "n": len(rows)}
            self._commit(out)
            return out
        last = float(rows[-1][4])
        try:
            tk = self.client.get_ticker(self.cfg.inst_id)
            last = float((tk.get("data") or [{}])[0].get("last") or last)
        except Exception:
            pass

        band = build_band(
            rows,
            last,
            lookback=int(self.cfg.lookback),
            band_atr_mult=float(self.cfg.band_atr_mult),
            band_pct=float(self.cfg.band_pct),
            grid_num_side=int(self.cfg.grid_num_side),
            tick=self.tick_sz,
            breakout_atr_mult=float(self.cfg.breakout_atr_mult),
        )
        tp = effective_tp(last, float(self.cfg.take_profit), maker_fee=float(self.cfg.maker_fee))
        margin_cap = eq * float(self.cfg.margin_cap_frac)
        base_sz = base_contracts(
            equity=eq,
            last=last,
            lever=float(self.cfg.lever),
            risk_frac=float(self.cfg.risk_frac),
            tp_points=tp,
            ct_val=self.ct_val,
            min_sz=self.min_sz,
            margin_cap=margin_cap,
            max_layers=int(self.cfg.max_layers),
        )

        long_sz, short_sz, long_avg, short_avg = self._positions()
        # only add martingale when that side is underwater
        long_uw = long_sz > 0 and long_avg > 0 and last < long_avg
        short_uw = short_sz > 0 and short_avg > 0 and last > short_avg
        allow_add = (not halt) and (not band.paused_breakout)

        intents = intent_book(
            band,
            last=last,
            base_sz=base_sz,
            tp=tp,
            long_pos=long_sz if long_uw else 0.0,
            short_pos=short_sz if short_uw else 0.0,
            mart_mult=float(self.cfg.martingale_mult),
            max_layers=int(self.cfg.max_layers),
            allow_add=allow_add,
            prefix=PREFIX,
        )

        # cooldown filter
        now = time.time()
        cool_cut = []
        for it in intents:
            until = self.state.cool_until.get(it["clOrdId"], 0)
            if until > now:
                cool_cut.append(it["clOrdId"])
        intents = [it for it in intents if it["clOrdId"] not in cool_cut]
        # cap pending density
        intents = intents[: int(self.cfg.max_pending)]

        pending = self._pending()
        pending_by = {o.get("clOrdId"): o for o in pending}
        wanted = {it["clOrdId"] for it in intents}

        if halt or band.paused_breakout:
            # cancel all strategy orders; keep positions (TP algos manage)
            cancelled = self._cancel(pending)
            action = "halt" if halt else "pause_breakout"
            out = {
                "action": action,
                "reason": halt or "price_outside_band",
                "last": last,
                "equity": round(eq, 2),
                "band": {
                    "lo": band.lo,
                    "hi": band.hi,
                    "mid": band.mid,
                    "step": band.step,
                    "atr": round(band.atr, 2),
                    "paused_breakout": band.paused_breakout,
                    "levels_buy": band.levels_buy,
                    "levels_sell": band.levels_sell,
                },
                "cancelled": cancelled,
                "base_sz": base_sz,
                "tp": tp,
                "long_sz": long_sz,
                "short_sz": short_sz,
                "pending": 0,
                "dry_run": self.cfg.dry_run,
            }
            self.state.last_action = action
            self._commit(out)
            log.info("tick action=%s last=%s", action, last)
            return out

        stale = [o for o in pending if (o.get("clOrdId") or "") not in wanted]
        cancelled = self._cancel(stale)

        # re-anchor: if band moved a lot, cancel-all and replace (handled via wanted set)
        placed: list[str] = []
        to_place: list[dict[str, Any]] = []
        for it in intents:
            cid = it["clOrdId"]
            if cid in pending_by:
                continue
            side = it["side"]
            pos_side = "long" if side == "buy" else "short"
            body = {
                "instId": self.cfg.inst_id,
                "tdMode": self.cfg.td_mode,
                "side": side,
                "posSide": pos_side,
                "ordType": "limit",
                "px": str(it["px"]),
                "sz": str(int(it["sz"])),
                "clOrdId": cid,
                "attachAlgoOrds": self._attach_tp(side, float(it["tp"])),
            }
            to_place.append(body)

        if to_place:
            if self.cfg.dry_run:
                log.info(
                    "[dry] place %d sample=%s",
                    len(to_place),
                    [{k: b[k] for k in ("clOrdId", "side", "px", "sz")} for b in to_place[:3]],
                )
                placed = [b["clOrdId"] for b in to_place]
                for b in to_place:
                    self.state.cool_until[b["clOrdId"]] = now + float(self.cfg.cooldown_sec)
            else:
                for i in range(0, len(to_place), 20):
                    chunk = to_place[i : i + 20]
                    try:
                        self.client.place_batch(chunk)
                        placed.extend(b["clOrdId"] for b in chunk)
                        for b in chunk:
                            self.state.cool_until[b["clOrdId"]] = now + float(
                                self.cfg.cooldown_sec
                            )
                    except Exception as e:
                        log.warning("place_batch failed (%s) → per order", e)
                        for b in chunk:
                            try:
                                self.client.place_order(b)
                                placed.append(b["clOrdId"])
                                self.state.cool_until[b["clOrdId"]] = now + float(
                                    self.cfg.cooldown_sec
                                )
                            except Exception as e2:
                                log.error("place %s: %s", b.get("clOrdId"), e2)

        # prune cool map
        self.state.cool_until = {
            k: v for k, v in self.state.cool_until.items() if v > now - 60
        }
        pending_n = len(self._pending()) if not self.cfg.dry_run else len(wanted)
        out = {
            "action": "sync",
            "last": last,
            "equity": round(eq, 2),
            "pnl_vs_seed": round(eq - float(self.cfg.seed_equity), 2),
            "band": {
                "lo": band.lo,
                "hi": band.hi,
                "mid": band.mid,
                "step": band.step,
                "atr": round(band.atr, 2),
                "paused_breakout": band.paused_breakout,
                "levels_buy": band.levels_buy,
                "levels_sell": band.levels_sell,
            },
            "tp": tp,
            "base_sz": base_sz,
            "martingale_mult": self.cfg.martingale_mult,
            "max_layers": self.cfg.max_layers,
            "long_sz": long_sz,
            "short_sz": short_sz,
            "wanted": len(wanted),
            "placed_now": placed,
            "cancelled": cancelled,
            "pending": pending_n,
            "intents": intents,
            "intents_sample": intents[:6],
            "dry_run": self.cfg.dry_run,
            "halt": None,
        }
        self.state.last_action = "sync"
        self.state.last_anchor_ts = now
        self._commit(out)
        log.info(
            "tick action=sync last=%s pending=%s placed=%s base=%s tp=%s band=%.1f-%.1f",
            last,
            pending_n,
            len(placed),
            base_sz,
            tp,
            band.lo,
            band.hi,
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


def config_from_recommend(**overrides: Any) -> GridLiveConfig:
    rec = _load_recommend()
    cfg = GridLiveConfig(
        lever=float(rec.get("lever") or 10),
        grid_num_side=int(rec.get("grid_num_side") or 10),
        lookback=int(rec.get("lookback") or 48),
        band_atr_mult=float(rec.get("band_atr_mult") or 1.2),
        band_pct=float(rec.get("band_pct") or 0.004),
        breakout_atr_mult=float(rec.get("breakout_atr_mult") or 1.8),
        take_profit=float(rec.get("take_profit") or 3.0),
        maker_fee=float(rec.get("maker_fee") or 0.0002),
        martingale_mult=float(min(float(rec.get("martingale_mult") or 1.4), 1.5)),
        max_layers=int(min(int(rec.get("max_layers") or 4), 4)),
        risk_frac=float(rec.get("risk_frac") or 0.012),
        margin_cap_frac=float(rec.get("margin_cap_frac") or 0.40),
        daily_loss_frac=float(rec.get("daily_loss_frac") or 0.04),
        cooldown_sec=float(rec.get("cooldown_sec") or 180),
        poll_sec=float(rec.get("poll_sec") or 15),
        reanchor_sec=float(rec.get("reanchor_sec") or 300),
        max_pending=int(rec.get("max_pending") or 40),
        seed_equity=float(rec.get("seed_equity") or 242.0),
        inst_id=str(rec.get("inst_id") or os.getenv("INST_ID") or INST_DEFAULT),
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    # hard safety: never allow infinite-style martingale
    cfg.martingale_mult = min(float(cfg.martingale_mult), 1.5)
    cfg.max_layers = min(int(cfg.max_layers), 4)
    return cfg
