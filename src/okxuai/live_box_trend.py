"""Live trader for dedicated trend-box strategy (not dense friction)."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .box import Box
from .box_trend import tag_trend_boxes, trend_plan
from .box_v2 import scan_boxes_v2
from .client import OkxClient
from .live_common import closed_candles_only, contracts_per_lot
from .paths import app_root

log = logging.getLogger("okxuai.live_trend")

CL_PREFIX = "xt"


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class TrendLiveConfig:
    inst_id: str = "XAU-USDT-SWAP"
    bar: str = "1H"
    td_mode: str = "cross"
    lever: float = 20.0
    entry_frac: float = 0.25
    tp_frac: float = 0.45
    rail_buffer: float = 1.0
    sma_n: int = 48
    min_slope: float = 0.0003
    min_box_width: float = 18.0
    break_buffer_pct: float = 0.02
    sz: str = ""  # empty → auto from margin*lever/max_lots
    poll_sec: float = 20.0
    dry_run: bool = False
    max_margin_usdt: float = 300.0
    pyramid: bool = False
    max_lots: int = 1
    pyramid_trigger_frac: float = 0.5
    pyramid_pullback_frac: float = 0.1
    pyramid_scale: float = 0.7
    v2_level_tol: float = 8.0
    v2_min_tests: int = 3
    v2_max_er: float = 0.4
    v2_min_edge_buf: float = 0.18
    candle_limit: int = 200
    use_closed_bars_only: bool = True


def config_trend_from_recommend(**overrides: Any) -> TrendLiveConfig:
    path = _runs() / "recommend_box_trend.json"
    rec: dict[str, Any] = {}
    if path.exists():
        try:
            rec = json.loads(path.read_text(encoding="utf-8")).get("params") or {}
        except Exception:
            pass
    cfg = TrendLiveConfig(
        entry_frac=float(rec.get("entry_frac") or 0.25),
        tp_frac=float(rec.get("tp_frac") or 0.45),
        rail_buffer=float(rec.get("rail_buffer") or 1.0),
        sma_n=int(rec.get("sma_n") or 48),
        min_slope=float(rec.get("min_slope") or 0.0003),
        min_box_width=float(rec.get("min_box_width") or 18.0),
        lever=float(rec.get("lever") or 20.0),
        max_margin_usdt=float(rec.get("margin") or rec.get("max_margin_usdt") or 300.0),
        pyramid=bool(rec.get("pyramid") or False),
        max_lots=int(rec.get("max_lots") or 1),
        pyramid_trigger_frac=float(rec.get("pyramid_trigger_frac") or 0.5),
        pyramid_pullback_frac=float(rec.get("pyramid_pullback_frac") or 0.1),
        pyramid_scale=float(rec.get("pyramid_scale") or 0.7),
        v2_level_tol=float(rec.get("v2_level_tol") or 8.0),
        v2_min_tests=int(rec.get("v2_min_tests") or 3),
        v2_max_er=float(rec.get("v2_max_er") or 0.4),
        v2_min_edge_buf=float(rec.get("v2_min_edge_buf") or 0.18),
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    return cfg


class LiveBoxTrendTrader:
    def __init__(self, client: OkxClient, cfg: TrendLiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state_path = _runs() / "live_box_trend_state.json"
        self.state: dict[str, Any] = self._load_state()
        self.ct_val: float = 0.001
        self.min_sz: float = 1.0

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"box_key": "", "cl_ord_id": "", "last_action": "init"}

    def _save_state(self) -> None:
        self.state["updated_at"] = time.time()
        self.state_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def fetch_candles(self) -> list[list[str]]:
        tip = self.client.get_candles(
            self.cfg.inst_id, bar=self.cfg.bar, limit=min(300, self.cfg.candle_limit)
        )
        rows = list(reversed(tip.get("data") or []))
        if self.cfg.use_closed_bars_only:
            rows = closed_candles_only(rows, self.cfg.bar)
        return rows

    def detect(self, candles: list[list[str]]) -> Optional[Box]:
        boxes = scan_boxes_v2(
            candles,
            level_tol=self.cfg.v2_level_tol,
            min_tests_each=self.cfg.v2_min_tests,
            max_er=self.cfg.v2_max_er,
            max_width_pct=2.5,
            max_width=50.0,
            require_reject=True,
            min_reject_each=1,
            min_edge_buf=self.cfg.v2_min_edge_buf,
            break_buffer_pct=self.cfg.break_buffer_pct,
        )
        boxes = [b for b in boxes if b.width >= self.cfg.min_box_width]
        boxes = tag_trend_boxes(
            candles, boxes, sma_n=self.cfg.sma_n, min_slope=self.cfg.min_slope
        )
        for b in reversed(boxes):
            if not b.broken:
                return b
        return None

    def last_price(self) -> float:
        t = self.client.get_ticker(self.cfg.inst_id)
        return float(t["data"][0]["last"])

    def lot_sz(self, last: float) -> str:
        if (self.cfg.sz or "").strip():
            return str(int(float(self.cfg.sz)))
        n = contracts_per_lot(
            last=last,
            margin_usdt=self.cfg.max_margin_usdt,
            lever=self.cfg.lever,
            max_lots=max(1, self.cfg.max_lots),
            ct_val=self.ct_val,
            min_sz=self.min_sz,
        )
        return str(n)

    def ensure_leverage(self) -> None:
        body = {
            "instId": self.cfg.inst_id,
            "mgnMode": self.cfg.td_mode,
            "lever": str(int(self.cfg.lever)),
        }
        for pos_side in ("long", "short"):
            try:
                self.client.set_leverage({**body, "posSide": pos_side})
            except Exception as e:
                log.warning("set_leverage %s: %s", pos_side, e)
        try:
            inst = self.client.get_instrument(self.cfg.inst_id)
            self.ct_val = float(inst.get("ctVal") or self.ct_val)
            self.min_sz = float(inst.get("minSz") or self.min_sz)
        except Exception as e:
            log.warning("instrument meta: %s", e)

    def _strategy_pending(self) -> list[dict[str, Any]]:
        data = self.client.get_orders_pending(inst_type="SWAP", inst_id=self.cfg.inst_id)
        return [o for o in (data.get("data") or []) if (o.get("clOrdId") or "").startswith(CL_PREFIX)]

    def _positions(self) -> list[dict[str, Any]]:
        data = self.client.get_positions(inst_id=self.cfg.inst_id)
        rows = []
        for p in data.get("data") or []:
            if abs(float(p.get("pos") or 0)) > 0:
                rows.append(p)
        return rows

    def cancel_strategy_orders(self) -> int:
        pending = self._strategy_pending()
        n = 0
        for o in pending:
            if self.cfg.dry_run:
                n += 1
                continue
            try:
                self.client.cancel_order(self.cfg.inst_id, ord_id=o.get("ordId"), cl_ord_id=o.get("clOrdId"))
                n += 1
            except Exception as e:
                log.warning("cancel %s: %s", o.get("clOrdId"), e)
        return n

    def flatten_positions(self) -> int:
        positions = self._positions()
        if not positions:
            return 0
        n = 0
        for p in positions:
            if abs(float(p.get("pos") or 0)) <= 0:
                continue
            pos_side = p.get("posSide") or None
            if self.cfg.dry_run:
                log.info("[dry] close-position %s %s", self.cfg.inst_id, pos_side)
                n += 1
                continue
            try:
                self.client.close_position(
                    self.cfg.inst_id,
                    mgn_mode=self.cfg.td_mode,
                    pos_side=pos_side if pos_side in ("long", "short") else None,
                    auto_cancel=True,
                )
                n += 1
            except Exception as e:
                log.error("close-position %s: %s — fallback market", pos_side, e)
                sz = abs(float(p.get("pos") or 0))
                side = "sell" if (pos_side == "long" or float(p["pos"]) > 0) else "buy"
                ps = pos_side if pos_side in ("long", "short") else "net"
                body = {
                    "instId": self.cfg.inst_id,
                    "tdMode": self.cfg.td_mode,
                    "side": side,
                    "posSide": ps,
                    "ordType": "market",
                    "sz": str(int(sz)),
                    "reduceOnly": True,
                    "clOrdId": f"{CL_PREFIX}F{int(time.time()) % 10_000_000}"[:32],
                }
                try:
                    self.client.place_order(body)
                    n += 1
                except Exception as e2:
                    log.error("flatten market: %s", e2)
        return n

    def box_broken_now(self, box: Box, last: float) -> Optional[str]:
        pad = box.width * self.cfg.break_buffer_pct
        if last > box.high + pad:
            return "up"
        if last < box.low - pad:
            return "down"
        return None

    def _force_flat(self, reason: str, last: float) -> dict[str, Any]:
        cancelled = self.cancel_strategy_orders()
        flat = self.flatten_positions()
        self.state["box_key"] = ""
        self.state["cl_ord_id"] = ""
        self.state["last_action"] = "flat"
        self.state["last_flat_reason"] = reason
        self._save_state()
        return {
            "action": "flat",
            "reason": reason,
            "last": last,
            "cancelled": cancelled,
            "flattened": flat,
        }

    def tick(self) -> dict[str, Any]:
        candles = self.fetch_candles()
        if len(candles) < 80:
            return {"action": "wait", "reason": "few_candles", "n": len(candles)}
        try:
            last = self.last_price()
        except Exception:
            last = float(candles[-1][4])

        box = self.detect(candles)
        if box is None:
            return self._force_flat("no_trend_box", last)

        br = self.box_broken_now(box, last)
        if br:
            return self._force_flat(f"box_broken_{br}", last)

        plan = trend_plan(
            box,
            entry_frac=self.cfg.entry_frac,
            rail_buffer=self.cfg.rail_buffer,
            tp_frac=self.cfg.tp_frac,
            pyramid=self.cfg.pyramid,
            pyramid_trigger_frac=self.cfg.pyramid_trigger_frac,
            max_lots=self.cfg.max_lots,
        )
        if not plan.get("side"):
            return self._force_flat("no_trend_side", last)

        key = f"{box.start_i}:{box.kind}:{round(box.low,1)}:{round(box.high,1)}"
        out: dict[str, Any] = {
            "action": "plan",
            "last": last,
            "kind": box.kind,
            "plan": {k: plan[k] for k in plan if k != "box"},
            "box": box.to_dict(),
            "pyramid": self.cfg.pyramid,
        }

        if self.cfg.dry_run:
            out["action"] = "dry_run"
            out["sz"] = self.lot_sz(last)
            self.state.update({"box_key": key, "last_action": "dry_run", "plan": out["plan"]})
            self._save_state()
            return out

        # box changed → cancel + flatten before re-place
        prev_key = self.state.get("box_key") or ""
        if prev_key and prev_key != key:
            log.info("trend box switch %s → %s", prev_key, key)
            self.cancel_strategy_orders()
            self.flatten_positions()
            self.state["cl_ord_id"] = ""

        if self.state.get("box_key") == key and self.state.get("cl_ord_id"):
            # still have working order or position for this box
            pending = self._strategy_pending()
            positions = self._positions()
            if pending or positions:
                out["action"] = "hold"
                out["clOrdId"] = self.state.get("cl_ord_id")
                out["pending"] = len(pending)
                out["positions"] = len(positions)
                return out
            # order gone and flat → allow re-place

        self.cancel_strategy_orders()

        side = plan["side"]
        zone = plan["entry_zone"]
        entry = zone[1] if side == "buy" else zone[0]
        if side == "buy" and zone[0] <= last <= zone[1]:
            entry = last
        if side == "sell" and zone[0] <= last <= zone[1]:
            entry = last

        tp = float(plan["tp"])
        pad = box.width * self.cfg.break_buffer_pct
        sl = box.low - pad if side == "buy" else box.high + pad
        sz = self.lot_sz(last)
        cl = f"{CL_PREFIX}{'B' if side == 'buy' else 'S'}{int(round(entry * 10))}"[:32]
        pos_side = "long" if side == "buy" else "short"
        order = {
            "instId": self.cfg.inst_id,
            "tdMode": self.cfg.td_mode,
            "side": side,
            "posSide": pos_side,
            "ordType": "limit",
            "px": str(round(entry, 1)),
            "sz": sz,
            "clOrdId": cl,
            "attachAlgoOrds": [
                {
                    "tpTriggerPx": str(round(tp, 1)),
                    "tpOrdPx": "-1",
                    "slTriggerPx": str(round(sl, 1)),
                    "slOrdPx": "-1",
                    "tpTriggerPxType": "last",
                    "slTriggerPxType": "last",
                }
            ],
        }
        try:
            resp = self.client.place_order(order)
            self.state.update(
                {
                    "box_key": key,
                    "cl_ord_id": cl,
                    "last_action": "placed",
                    "plan": out["plan"],
                    "sz": sz,
                    "resp": str(resp)[:300],
                }
            )
            self._save_state()
            out["action"] = "placed"
            out["order"] = {"px": entry, "tp": tp, "sl": sl, "sz": sz, "clOrdId": cl}
            out["resp"] = resp
        except Exception as e:
            log.exception("place failed")
            self.state["last_action"] = "error"
            self.state["last_error"] = str(e)[:300]
            self._save_state()
            out["action"] = "error"
            out["error"] = str(e)[:300]
        return out

    def run_forever(self, stop_flag=None) -> None:  # noqa: ANN001
        self.ensure_leverage()
        log.info(
            "trend-live start entry_frac=%s tp_frac=%s sma=%s margin=%s closed_bars=%s dry=%s",
            self.cfg.entry_frac,
            self.cfg.tp_frac,
            self.cfg.sma_n,
            self.cfg.max_margin_usdt,
            self.cfg.use_closed_bars_only,
            self.cfg.dry_run,
        )
        while True:
            if stop_flag and stop_flag():
                break
            try:
                out = self.tick()
                log.info(
                    "tick action=%s kind=%s last=%s reason=%s",
                    out.get("action"),
                    out.get("kind"),
                    out.get("last"),
                    out.get("reason"),
                )
            except Exception:
                log.exception("tick error")
            time.sleep(self.cfg.poll_sec)
