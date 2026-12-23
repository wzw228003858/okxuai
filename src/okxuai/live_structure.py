"""Live structure trader: predict → track → per-kind strategy sync."""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .client import OkxClient
from .live_common import (
    LEVER_FULL,
    closed_candles_only,
    contracts_full_lever_safe,
    contracts_per_lot,
    rails_moved,
    structure_sl_px,
    structure_tp_px,
)
from .paths import app_root
from .strategies import StrategyRouter
from .strategies.base import OrderIntent, StrategyPlan
from .structure import StructureKind, StructureState, risk_for, set_dense_thresholds
from .structure_detect import discover, update_structure
from .structure_gates import build_gate_context, fetch_eur_candles
from .structure_handover import decide_handover

log = logging.getLogger("okxuai.live_structure")

INST_DEFAULT = "XAU-USDT-SWAP"
ALL_PREFIXES = ("xw", "xm", "xt", "cu", "cd", "tr", "hz")


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    path = _runs() / "recommend_structure.json"
    defaults: dict[str, Any] = {
        "use_15m_assist": True,
        "break_confirm_bars": 1,
        "poll_sec": 20.0,
        "lever": 20.0,
        "max_margin_usdt": 0.0,
        "seed_equity_usdt": 268.0,
        "lever_full": True,
        "margin_usage": 0.92,
        "max_equity_loss_at_sl": 0.85,
        "attach_sl": True,
        "overlay_enabled": False,
        "use_dxy_bias": True,
        "use_news_halt": True,
        "dense_wide": {"max_lots": 0, "step": 3.0, "take_profit": 16.0, "edge_frac": 0.25, "trade_soft_dense": False},
        "dense_mid": {"max_lots": 0, "step": 1.0, "take_profit": 10.0, "edge_frac": 0.30, "trade_soft_dense": False},
        "dense_tight": {"max_lots": 0, "step": 1.0, "take_profit": 5.0, "edge_frac": 0.20, "trade_soft_dense": False},
        "channel_up": {"max_lots": 2, "edge_frac": 0.25, "tp_frac": 0.70, "take_profit": 14.0, "trade_soft_dense": False},
        "channel_down": {"max_lots": 0, "edge_frac": 0.22, "tp_frac": 0.55, "take_profit": 10.0, "trade_soft_dense": False},
    }
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            params = raw.get("params") or raw
            defaults.update(params)
        except Exception as e:
            log.warning("recommend_structure load: %s", e)
    return defaults


@dataclass
class StructureLiveConfig:
    inst_id: str = INST_DEFAULT
    bar: str = "1H"
    td_mode: str = "cross"
    lever: float = LEVER_FULL  # always 20x 拉满
    max_margin_usdt: float = 0.0  # 0 = use full available equity
    seed_equity_usdt: float = 268.0  # fallback / dry-run seed when balance unread
    margin_usage: float = 0.92  # fraction of avail equity to deploy
    max_equity_loss_at_sl: float = 0.85  # SL hit must not exceed this equity fraction
    poll_sec: float = 20.0
    candle_limit: int = 300
    dry_run: bool = False
    use_closed_bars_only: bool = True
    require_hedge: bool = True
    use_15m_assist: bool = True
    break_confirm_bars: int = 1
    attach_sl: bool = True  # required for anti-liq
    use_dxy_bias: bool = True
    use_news_halt: bool = True
    risk_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class StructureLiveState:
    structure_id: str = ""
    kind: str = "transition"
    last_action: str = "init"
    last_error: str = ""
    placed: list[str] = field(default_factory=list)
    structure: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0

    def save(self) -> None:
        path = _runs() / "live_structure_state.json"
        path.write_text(
            json.dumps(
                {
                    "structure_id": self.structure_id,
                    "kind": self.kind,
                    "last_action": self.last_action,
                    "last_error": self.last_error,
                    "placed": self.placed,
                    "structure": self.structure,
                    "updated_at": self.updated_at,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls) -> "StructureLiveState":
        path = _runs() / "live_structure_state.json"
        if path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                return cls(
                    structure_id=d.get("structure_id") or "",
                    kind=d.get("kind") or "transition",
                    last_action=d.get("last_action") or "",
                    last_error=d.get("last_error") or "",
                    placed=list(d.get("placed") or []),
                    structure=dict(d.get("structure") or {}),
                    updated_at=float(d.get("updated_at") or 0),
                )
            except Exception:
                pass
        return cls()


def config_structure_from_recommend(**overrides: Any) -> StructureLiveConfig:
    rec = _load_recommend()
    set_dense_thresholds(
        tight_max=float(rec["tight_max"]) if rec.get("tight_max") is not None else None,
        mid_max=float(rec["mid_max"]) if rec.get("mid_max") is not None else None,
    )
    risks = {
        k: dict(rec.get(k) or {})
        for k in ("dense_wide", "dense_mid", "dense_tight", "channel_up", "channel_down")
    }
    # 0 = uncapped; explicit positive value still honored
    raw_m = rec.get("max_margin_usdt", rec.get("margin", 0))
    try:
        margin = float(raw_m if raw_m is not None else 0)
    except (TypeError, ValueError):
        margin = 0.0
    try:
        seed_eq = float(rec.get("seed_equity_usdt") or 268.0)
    except (TypeError, ValueError):
        seed_eq = 268.0
    cfg = StructureLiveConfig(
        lever=LEVER_FULL,  # 强制 20x 拉满
        max_margin_usdt=margin,
        seed_equity_usdt=max(1.0, seed_eq),
        margin_usage=float(rec.get("margin_usage") or 0.92),
        max_equity_loss_at_sl=float(rec.get("max_equity_loss_at_sl") or 0.85),
        poll_sec=float(rec.get("poll_sec") or 20),
        use_15m_assist=bool(rec.get("use_15m_assist", True)),
        break_confirm_bars=int(rec.get("break_confirm_bars") or 1),
        attach_sl=True,  # 防爆仓必须带结构止损
        use_dxy_bias=bool(rec.get("use_dxy_bias", True)),
        use_news_halt=bool(rec.get("use_news_halt", True)),
        risk_overrides=risks,
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    cfg.lever = LEVER_FULL
    cfg.attach_sl = True
    # force per-kind lever 20
    for _name, ov in cfg.risk_overrides.items():
        if isinstance(ov, dict):
            ov["lever"] = LEVER_FULL
    return cfg


class LiveStructureTrader:
    def __init__(self, client: OkxClient, cfg: StructureLiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = StructureLiveState.load()
        self.router = StrategyRouter(cfg.risk_overrides)
        self.ct_val = 0.001  # OKX XAU-USDT-SWAP ctVal; preflight overwrites
        self.min_sz = 1.0
        self.tick_sz = 0.1
        self._preflight_ok = False
        self._structure = (
            StructureState.from_dict(self.state.structure)
            if self.state.structure
            else StructureState(kind=StructureKind.TRANSITION, use_15m_assist=cfg.use_15m_assist)
        )
        self._structure.use_15m_assist = cfg.use_15m_assist
        self._eur_cache: list[list[str]] = []
        self._eur_cache_at: float = 0.0
        self._equity_cache: float = 0.0
        self._equity_cache_at: float = 0.0
        self.cfg.lever = LEVER_FULL
        self.cfg.attach_sl = True

    def _avail_equity_usdt(self) -> float:
        """USDT available equity; cached ~15s. Falls back to seed (~268), never 2000."""
        now = time.time()
        if self._equity_cache > 0 and now - self._equity_cache_at < 15:
            return self._equity_cache
        eq = 0.0
        try:
            bal = self.client.get_balance("USDT")
            row = (bal.get("data") or [{}])[0]
            for d in row.get("details") or []:
                if d.get("ccy") == "USDT":
                    # prefer total equity; availEq shrinks when margin frozen
                    eq = float(d.get("eq") or d.get("availEq") or d.get("availBal") or 0)
                    break
            if eq <= 0:
                eq = float(row.get("availEq") or row.get("totalEq") or 0)
        except Exception as e:
            log.warning("balance: %s", e)
        if eq <= 0:
            if self.cfg.max_margin_usdt > 0:
                eq = float(self.cfg.max_margin_usdt)
            else:
                eq = float(self.cfg.seed_equity_usdt or 268.0)
            log.warning("equity unread → seed %.2f U", eq)
        # optional hard budget still caps deployable equity
        if self.cfg.max_margin_usdt > 0:
            eq = min(eq, float(self.cfg.max_margin_usdt))
        self._equity_cache = eq
        self._equity_cache_at = now
        return eq

    def _cached_eur_candles(self) -> list[list[str]]:
        if not self.cfg.use_dxy_bias:
            return []
        now = time.time()
        if self._eur_cache and now - self._eur_cache_at < 3600:
            return self._eur_cache
        rows = fetch_eur_candles(self.client, bar="1D", limit=30)
        if rows:
            self._eur_cache = rows
            self._eur_cache_at = now
        return self._eur_cache

    def preflight(self) -> dict[str, Any]:
        report: dict[str, Any] = {"ok": True, "checks": []}

        def _ok(name: str, detail: Any) -> None:
            report["checks"].append({"name": name, "ok": True, "detail": detail})

        def _fail(name: str, detail: Any) -> None:
            report["ok"] = False
            report["checks"].append({"name": name, "ok": False, "detail": detail})

        try:
            cfg = self.client.get_account_config()
            row = (cfg.get("data") or [{}])[0]
            pos_mode = row.get("posMode") or ""
            if self.cfg.require_hedge and pos_mode != "long_short_mode":
                _fail("posMode", f"需要双向持仓 long_short_mode，当前={pos_mode}")
            else:
                _ok("posMode", pos_mode)
        except Exception as e:
            _fail("account_config", str(e)[:200])

        try:
            inst = self.client.get_instrument(self.cfg.inst_id)
            self.ct_val = float(inst.get("ctVal") or 0.001)
            self.min_sz = float(inst.get("minSz") or 1)
            self.tick_sz = float(inst.get("tickSz") or 0.1)
            _ok("instrument", {"instId": self.cfg.inst_id, "ctVal": self.ct_val, "minSz": self.min_sz})
        except Exception as e:
            _fail("instrument", str(e)[:200])

        if not self.cfg.dry_run:
            try:
                body = {
                    "instId": self.cfg.inst_id,
                    "mgnMode": self.cfg.td_mode,
                    "lever": str(int(LEVER_FULL)),
                }
                for pos_side in ("long", "short"):
                    self.client.set_leverage({**body, "posSide": pos_side})
                _ok("leverage", f"{LEVER_FULL}x full")
            except Exception as e:
                _fail("leverage", str(e)[:200])

        try:
            eq = self._avail_equity_usdt()
            _ok(
                "equity_usdt",
                {
                    "avail": round(eq, 2),
                    "seed": round(float(self.cfg.seed_equity_usdt), 2),
                    "max_margin_usdt": float(self.cfg.max_margin_usdt),
                    "margin_usage": float(self.cfg.margin_usage),
                    "lever": int(LEVER_FULL),
                    "note": "max_margin=0 → 用可用余额；否则硬封顶",
                },
            )
        except Exception as e:
            _fail("equity_usdt", str(e)[:200])

        self._preflight_ok = report["ok"]
        # reconcile: if restored structure_id but exchange orders mismatch, cancel stale prefixes
        try:
            self._reconcile_on_boot()
        except Exception as e:
            log.warning("reconcile: %s", e)
        return report

    def _reconcile_on_boot(self) -> None:
        pending = self._pending(prefixes=ALL_PREFIXES)
        if not pending:
            return
        active_pref = self._structure.kind.order_prefix if self._structure.kind.is_tradable else ""
        stale = [
            o
            for o in pending
            if active_pref and not (o.get("clOrdId") or "").startswith(active_pref)
        ]
        if not active_pref:
            stale = pending
        if stale and not self.cfg.dry_run:
            log.info("boot reconcile cancel %d orders", len(stale))
            self._cancel_orders(stale)
        elif stale:
            log.info("[dry] boot reconcile would cancel %d", len(stale))

    def fetch_candles(self, bar: str | None = None) -> list[list[str]]:
        """Disk-backed candles; only gap-fill + tip refresh over the network."""
        from .history import ensure_candles

        bar = bar or self.cfg.bar
        rows = ensure_candles(
            self.cfg.inst_id,
            bar,
            limit=int(self.cfg.candle_limit),
            tip_limit=min(100, max(30, int(self.cfg.candle_limit))),
            seed_months=6.0 if bar in ("15m", "15M") else 14.0,
        )
        if self.cfg.use_closed_bars_only:
            rows = closed_candles_only(rows, bar)
        return rows

    def last_price(self) -> float:
        t = self.client.get_ticker(self.cfg.inst_id)
        return float(t["data"][0]["last"])

    def _pending(self, *, prefixes: tuple[str, ...]) -> list[dict[str, Any]]:
        try:
            data = self.client.get_orders_pending(inst_type="SWAP", inst_id=self.cfg.inst_id)
        except Exception as e:
            log.warning("pending: %s", e)
            return []
        out = []
        for o in data.get("data") or []:
            cid = o.get("clOrdId") or ""
            if any(cid.startswith(p) for p in prefixes):
                out.append(o)
        return out

    def _positions(self) -> list[dict[str, Any]]:
        try:
            data = self.client.get_positions(inst_id=self.cfg.inst_id)
        except Exception as e:
            log.warning("positions: %s", e)
            return []
        return [p for p in (data.get("data") or []) if float(p.get("pos") or 0) != 0]

    def _cancel_orders(self, orders: list[dict[str, Any]]) -> int:
        if not orders:
            return 0
        if self.cfg.dry_run:
            log.info("[dry] cancel %d", len(orders))
            return len(orders)
        n = 0
        for i in range(0, len(orders), 20):
            chunk = orders[i : i + 20]
            body = [{"instId": self.cfg.inst_id, "ordId": o["ordId"]} for o in chunk]
            try:
                self.client.cancel_batch(body)
                n += len(chunk)
            except Exception as e:
                log.error("cancel_batch: %s", e)
                for o in chunk:
                    try:
                        self.client.cancel_order(self.cfg.inst_id, ord_id=o["ordId"])
                        n += 1
                    except Exception as e2:
                        log.error("cancel %s: %s", o.get("ordId"), e2)
        return n

    def cancel_prefixes(self, prefixes: list[str]) -> int:
        prefs = tuple(prefixes) if prefixes else ALL_PREFIXES
        return self._cancel_orders(self._pending(prefixes=prefs))

    def flatten_positions(self) -> int:
        positions = self._positions()
        if not positions:
            return 0
        n = 0
        for p in positions:
            pos_side = p.get("posSide") or None
            if self.cfg.dry_run:
                log.info("[dry] close %s", pos_side)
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
                log.error("close-position: %s", e)
        return n

    def _contracts_for(self, kind: StructureKind, last: float, state: Optional[StructureState] = None) -> int:
        from .structure import resolve_channel_risk

        ov = self.cfg.risk_overrides.get(kind.value) or {}
        if kind.is_channel and state is not None:
            risk, _band = resolve_channel_risk(kind, ov, state)
        else:
            risk = risk_for(kind, ov)
        lots = max(int(risk.max_lots), 1)
        equity = self._avail_equity_usdt()
        # Channel/dense books are dual-rail — size vs the *tighter* SL so shorts
        # at the upper rail are not sized with the far lower-rail long stop.
        if state is not None and state.kind.is_tradable:
            sides = ("buy", "sell") if (state.kind.is_channel or state.kind.is_dense) else (
                ("sell",) if state.kind == StructureKind.CHANNEL_DOWN else ("buy",)
            )
            ns: list[int] = []
            for side in sides:
                sl = structure_sl_px(state, side=side, last=last)
                ns.append(
                    contracts_full_lever_safe(
                        last=last,
                        sl_px=sl,
                        equity_usdt=equity,
                        max_lots=lots,
                        ct_val=self.ct_val,
                        min_sz=self.min_sz,
                        lever=LEVER_FULL,
                        margin_usage=float(self.cfg.margin_usage),
                        max_equity_loss=float(self.cfg.max_equity_loss_at_sl),
                    )
                )
            return max(int(self.min_sz), min(ns) if ns else int(self.min_sz))
        side = "sell" if kind == StructureKind.CHANNEL_DOWN else "buy"
        sl = last * (1 - 1 / LEVER_FULL) if side == "buy" else last * (1 + 1 / LEVER_FULL)
        return contracts_full_lever_safe(
            last=last,
            sl_px=sl,
            equity_usdt=equity,
            max_lots=lots,
            ct_val=self.ct_val,
            min_sz=self.min_sz,
            lever=LEVER_FULL,
            margin_usage=float(self.cfg.margin_usage),
            max_equity_loss=float(self.cfg.max_equity_loss_at_sl),
        )

    def _cl_id(self, intent: OrderIntent) -> str:
        tag = intent.tag.replace("_", "")[:28]
        return tag[:32]

    def sync_plan(
        self,
        plan: StrategyPlan,
        state: StructureState,
        last: float,
        *,
        refresh_pending: bool = False,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": plan.action,
            "kind": plan.kind.value,
            "plan": plan.to_dict(),
            "last": last,
        }
        cxl = 0
        # Do NOT wipe own resting book every tick — that caused cancel/re-place churn.
        # Own-prefix sync is diff-based below; only cancel foreign prefixes up front
        # (kind switch). Idle/flatten still cancel everything requested.
        own_pref = plan.kind.order_prefix if getattr(plan.kind, "is_tradable", False) else ""
        req = list(plan.cancel_prefixes or [])
        if plan.flatten or plan.action in ("idle", "flatten"):
            to_cxl = req
        else:
            to_cxl = [p for p in req if p and p != own_pref]
        if to_cxl:
            cxl = self.cancel_prefixes(to_cxl)
        out["cancelled"] = cxl

        if plan.flatten:
            flat = self.flatten_positions()
            out["flattened"] = flat
            out["action"] = "flatten"
            # peer/nested handover: flatten then arm new book same tick
            if not plan.continue_place or plan.action in ("idle",) or not plan.orders:
                return out
            out["action"] = "handover_place"

        if plan.action in ("idle",) or not plan.orders:
            return out

        # sync wanted vs pending for this kind prefix only
        pref = plan.kind.order_prefix
        pending = self._pending(prefixes=(pref,))
        pending_by = {o.get("clOrdId"): o for o in pending}
        wanted = []
        for intent in plan.orders:
            # resting book only — skip marketable crosses (broke short SL attach)
            if intent.side == "buy" and float(intent.px) >= float(last) - 0.05:
                continue
            if intent.side == "sell" and float(intent.px) <= float(last) + 0.05:
                continue
            cid = self._cl_id(intent)
            wanted.append((cid, intent))
        wanted_ids = {c for c, _ in wanted}
        stale = [o for o in pending if (o.get("clOrdId") or "") not in wanted_ids]
        # rails moved: same cid but stale px/TP/SL — cancel so we re-place fresh attachAlgo
        if refresh_pending:
            refresh = [pending_by[c] for c, _ in wanted if c in pending_by]
            if refresh:
                stale = stale + [o for o in refresh if o not in stale]
                for c, _ in wanted:
                    pending_by.pop(c, None)
        if stale:
            out["cancelled"] = cxl + self._cancel_orders(stale)
            out["pending_refreshed"] = bool(refresh_pending)

        risk = risk_for(plan.kind, self.cfg.risk_overrides.get(plan.kind.value))
        per = self._contracts_for(plan.kind, last, state)
        positions = self._positions()
        open_contracts = sum(abs(float(p.get("pos") or 0)) for p in positions)
        open_lots = int(round(open_contracts / max(per, 1)))
        live_pending = self._pending(prefixes=(pref,))
        # dense ladders: more resting levels; channel: few
        pending_cap = max(int(risk.max_lots) * (6 if plan.kind.is_dense else 2), int(risk.max_lots))
        room = max(0, pending_cap - open_lots - len(live_pending))
        # split size across resting depth so simultaneous fills ≈ max_lots notional
        if plan.kind.is_dense and pending_cap > int(risk.max_lots):
            depth = max(int(risk.max_lots), min(len(wanted), pending_cap))
            per = max(int(self.min_sz), int(per * max(int(risk.max_lots), 1) / depth))

        placed_now = []
        to_place: list[tuple[str, dict[str, Any]]] = []
        for cid, intent in wanted:
            if cid in pending_by:
                continue
            if room <= 0:
                break
            body = self._order_body(intent, state, last, per, cid)
            if self.cfg.dry_run:
                log.info("[dry] place %s", body)
                placed_now.append(cid)
                room -= 1
                continue
            to_place.append((cid, body))
            room -= 1
        # batch first (fewer SSL round-trips); fall back per-order
        if to_place:
            try:
                self.client.place_batch([b for _, b in to_place])
                placed_now.extend([c for c, _ in to_place])
            except Exception as e:
                log.warning("place_batch failed (%s) — per order", e)
                for cid, body in to_place:
                    try:
                        self.client.place_order(body)
                        placed_now.append(cid)
                    except Exception as e2:
                        msg = str(e2)
                        # already resting on book = success for always-on
                        if "51016" in msg or "already exists" in msg.lower():
                            placed_now.append(cid)
                            log.info("place %s already live", cid)
                            continue
                        log.error("place %s: %s", cid, e2)
                        out["last_error"] = msg[:200]

        out["wanted"] = len(wanted)
        out["placed_now"] = placed_now
        out["pending"] = len(self._pending(prefixes=(pref,)))
        out["open_lots"] = open_lots
        out["sz_per_lot"] = per
        out["lever"] = LEVER_FULL
        out["equity_usdt"] = round(self._equity_cache or self._avail_equity_usdt(), 2)
        out["action"] = "sync"
        return out

    def _protective_targets(
        self, state: StructureState, *, side: str, last: float
    ) -> tuple[float, float]:
        ov = self.cfg.risk_overrides.get(state.kind.value) or {}
        risk = risk_for(state.kind, ov)
        if state.kind.is_channel:
            from .structure import resolve_channel_risk

            risk, _ = resolve_channel_risk(state.kind, ov, state)
        tp = structure_tp_px(
            state,
            side=side,
            last=last,
            tp_frac=float(getattr(risk, "tp_frac", 0.65) or 0.65),
            take_profit=float(getattr(risk, "take_profit", 10.0) or 10.0),
        )
        sl = structure_sl_px(state, side=side, last=last)
        return tp, sl

    def _algo_pending_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for ord_type in ("conditional", "oco"):
            try:
                data = self.client.get_orders_algo_pending(
                    inst_type="SWAP",
                    inst_id=self.cfg.inst_id,
                    ord_type=ord_type,
                )
                rows.extend(data.get("data") or [])
            except Exception as e:
                log.warning("orders-algo-pending %s: %s", ord_type, e)
        return rows

    def sync_protective(
        self,
        state: StructureState,
        last: float,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """
        When living rails move (same structure_id), amend open-position TP/SL
        to the new envelope. Does not flatten / reverse — that is handover's job.
        """
        out: dict[str, Any] = {"amended": [], "placed_algo": [], "skipped": False}
        if not state.kind.is_tradable or state.width() <= 0:
            out["skipped"] = True
            return out
        positions = self._positions()
        if not positions:
            out["skipped"] = True
            return out

        # map posSide → targets
        targets: dict[str, tuple[float, float]] = {}
        for p in positions:
            try:
                qty = abs(float(p.get("pos") or 0))
            except Exception:
                qty = 0.0
            if qty <= 1e-12:
                continue
            ps = str(p.get("posSide") or "")
            if ps not in ("long", "short"):
                ps = "long" if float(p.get("pos") or 0) > 0 else "short"
            side = "buy" if ps == "long" else "sell"
            targets[ps] = self._protective_targets(state, side=side, last=last)

        if not targets:
            out["skipped"] = True
            return out

        if self.cfg.dry_run:
            for ps, (tp, sl) in targets.items():
                log.info("[dry] protective %s tp=%s sl=%s force=%s", ps, tp, sl, force)
                out["amended"].append({"posSide": ps, "tp": tp, "sl": sl, "dry": True})
            return out

        algos = self._algo_pending_rows()
        matched_sides: set[str] = set()
        min_delta = 0.4

        for a in algos:
            ps = str(a.get("posSide") or "")
            if ps not in targets:
                continue
            tp_new, sl_new = targets[ps]
            # never amend into an immediately marketable stop
            pad = max(abs(float(last)) * 0.001, 0.5)
            if ps == "long" and sl_new >= float(last):
                sl_new = round(float(last) - pad, 1)
            if ps == "short" and sl_new <= float(last):
                sl_new = round(float(last) + pad, 1)
            if ps == "long" and tp_new <= float(last):
                tp_new = round(float(last) + pad, 1)
            if ps == "short" and tp_new >= float(last):
                tp_new = round(float(last) - pad, 1)
            try:
                tp_old = float(a.get("tpTriggerPx") or 0) or None
                sl_old = float(a.get("slTriggerPx") or 0) or None
            except Exception:
                tp_old, sl_old = None, None
            need_tp = tp_old is None or abs(tp_old - tp_new) >= min_delta
            need_sl = self.cfg.attach_sl and (sl_old is None or abs(sl_old - sl_new) >= min_delta)
            if not force and not need_tp and not need_sl:
                matched_sides.add(ps)
                continue
            algo_id = a.get("algoId")
            if not algo_id:
                continue
            body: dict[str, Any] = {
                "instId": self.cfg.inst_id,
                "algoId": str(algo_id),
            }
            if need_tp or force:
                body["newTpTriggerPx"] = str(tp_new)
                body["newTpOrdPx"] = "-1"
            if (need_sl or force) and self.cfg.attach_sl:
                body["newSlTriggerPx"] = str(sl_new)
                body["newSlOrdPx"] = "-1"
            try:
                self.client.amend_algo_order(body)
                matched_sides.add(ps)
                out["amended"].append(
                    {
                        "algoId": algo_id,
                        "posSide": ps,
                        "tp": tp_new,
                        "sl": sl_new,
                    }
                )
                log.info(
                    "amended protective algo=%s side=%s tp=%s sl=%s",
                    algo_id,
                    ps,
                    tp_new,
                    sl_new,
                )
            except Exception as e:
                log.error("amend-algo %s: %s", algo_id, e)
                out["last_error"] = str(e)[:200]

        # no existing algo for a live side → place OCO protective
        for ps, (tp_new, sl_new) in targets.items():
            if ps in matched_sides:
                continue
            pos_row = next(
                (p for p in positions if str(p.get("posSide") or "") == ps
                 or (ps == "long" and float(p.get("pos") or 0) > 0)
                 or (ps == "short" and float(p.get("pos") or 0) < 0)),
                None,
            )
            if not pos_row:
                continue
            try:
                sz = str(abs(int(float(pos_row.get("pos") or 0))))
            except Exception:
                continue
            if sz in ("0", ""):
                continue
            close_side = "sell" if ps == "long" else "buy"
            tp_new, sl_new = targets[ps]
            pad = max(abs(float(last)) * 0.001, 0.5)
            if ps == "long" and sl_new >= float(last):
                sl_new = round(float(last) - pad, 1)
            if ps == "short" and sl_new <= float(last):
                sl_new = round(float(last) + pad, 1)
            if ps == "long" and tp_new <= float(last):
                tp_new = round(float(last) + pad, 1)
            if ps == "short" and tp_new >= float(last):
                tp_new = round(float(last) - pad, 1)
            body = {
                "instId": self.cfg.inst_id,
                "tdMode": self.cfg.td_mode,
                "side": close_side,
                "posSide": ps,
                "ordType": "oco",
                "sz": sz,
                "tpTriggerPx": str(tp_new),
                "tpOrdPx": "-1",
                "tpTriggerPxType": "last",
            }
            if self.cfg.attach_sl:
                body["slTriggerPx"] = str(sl_new)
                body["slOrdPx"] = "-1"
                body["slTriggerPxType"] = "last"
            try:
                self.client.place_algo_order(body)
                out["placed_algo"].append({"posSide": ps, "tp": tp_new, "sl": sl_new})
                log.info("placed protective oco side=%s tp=%s sl=%s", ps, tp_new, sl_new)
            except Exception as e:
                log.error("place-algo protective: %s", e)
                out["last_error"] = str(e)[:200]
        return out

    def _order_body(
        self,
        intent: OrderIntent,
        state: StructureState,
        last: float,
        sz: int,
        cid: str,
    ) -> dict[str, Any]:
        pos_side = "long" if intent.side == "buy" else "short"
        body: dict[str, Any] = {
            "instId": self.cfg.inst_id,
            "tdMode": self.cfg.td_mode,
            "side": intent.side,
            "posSide": pos_side,
            "ordType": "limit",
            "px": str(round(intent.px, 1)),
            "sz": str(max(int(self.min_sz), int(sz) * max(int(intent.sz_lots), 1))),
            "clOrdId": cid,
        }
        algo: dict[str, str] = {
            "tpTriggerPx": str(round(intent.tp, 1)),
            "tpOrdPx": "-1",
            "tpTriggerPxType": "last",
        }
        if self.cfg.attach_sl and state.width() > 0:
            sl = float(structure_sl_px(state, side=intent.side, last=last))
        else:
            frac = 0.70 / LEVER_FULL
            sl = round(last * (1 - frac), 1) if intent.side == "buy" else round(last * (1 + frac), 1)
        px = float(intent.px)
        pad = max(abs(px) * 0.001, 0.5)
        if intent.side == "buy":
            ref = min(px, float(last))
            if sl >= ref:
                sl = round(ref - pad, 1)
        else:
            ref = max(px, float(last))
            if sl <= ref:
                sl = round(ref + pad, 1)
        algo["slTriggerPx"] = str(sl)
        algo["slOrdPx"] = "-1"
        algo["slTriggerPxType"] = "last"
        body["attachAlgoOrds"] = [algo]
        return body

    def tick(self) -> dict[str, Any]:
        candles_1h = self.fetch_candles("1H")
        if len(candles_1h) < 40:
            out = {"action": "wait", "reason": "not_enough_candles", "n": len(candles_1h)}
            self._commit(out)
            return out

        candles_15m = None
        if self.cfg.use_15m_assist:
            try:
                candles_15m = self.fetch_candles("15m")
            except Exception as e:
                log.warning("15m fetch: %s", e)

        last = float(candles_1h[-1][4])
        try:
            last = self.last_price()
        except Exception:
            pass

        prev_st = StructureState.from_dict(self._structure.to_dict())
        gate = build_gate_context(
            client=None,
            eur_candles=self._cached_eur_candles() if self.cfg.use_dxy_bias else None,
            use_dxy=self.cfg.use_dxy_bias,
            use_news=self.cfg.use_news_halt,
        )
        self._structure = update_structure(
            self._structure,
            candles_1h,
            candles_15m=candles_15m,
            last=last,
            break_confirm_bars=self.cfg.break_confirm_bars,
            gate=gate,
            news_halt=gate.news_halt,
        )
        # only replace truly disabled structures with an armed alternative
        note = self._structure.note or ""
        ov = self.cfg.risk_overrides.get(self._structure.kind.value) or {}
        disabled = int(ov.get("max_lots") or 0) <= 0
        if self._structure.kind.is_channel:
            from .structure import resolve_channel_risk

            risk_now, _ = resolve_channel_risk(self._structure.kind, ov, self._structure)
            disabled = int(risk_now.max_lots) <= 0
        if disabled and self._structure.kind.is_tradable:
            alt = discover(
                candles_1h,
                candles_15m=candles_15m,
                use_15m_assist=self.cfg.use_15m_assist,
                allow_soft=True,
            )
            take = False
            if alt.kind.is_channel:
                from .structure import resolve_channel_risk

                alt_ov = self.cfg.risk_overrides.get(alt.kind.value) or {}
                risk_ch, _band = resolve_channel_risk(alt.kind, alt_ov, alt)
                take = int(risk_ch.max_lots) > 0
            elif alt.kind.is_dense:
                alt_lots = int((self.cfg.risk_overrides.get(alt.kind.value) or {}).get("max_lots") or 0)
                take = alt_lots > 0
            if take:
                alt.session = self._structure.session
                alt.dxy_bias = self._structure.dxy_bias
                alt.news_halt = self._structure.news_halt
                alt.note = (alt.note or "") + "|prefer_armed"
                self._structure = alt

        moved = rails_moved(prev_st, self._structure, eps=0.5)
        plan = self.router.plan(self._structure, last=last)
        # refine overlap when box/channel / structure_id switches
        ho = decide_handover(
            prev_st,
            self._structure,
            last=last,
            positions=self._positions(),
        )
        if ho.mode != "none":
            for pfx in ho.cancel_prefixes:
                if pfx and pfx not in plan.cancel_prefixes:
                    plan.cancel_prefixes = list(plan.cancel_prefixes) + [pfx]
            if ho.flatten:
                plan.flatten = True
                if not ho.continue_place:
                    plan.action = "flatten"
            plan.continue_place = bool(ho.continue_place and plan.orders)
            plan.detail = dict(plan.detail or {})
            plan.detail["handover"] = ho.to_dict()
        # news halt: always cancel + flatten even if already in transition
        if gate.news_halt:
            plan.flatten = True
            plan.continue_place = False
            plan.action = "flatten"
            for pfx in ALL_PREFIXES:
                if pfx not in plan.cancel_prefixes:
                    plan.cancel_prefixes = list(plan.cancel_prefixes) + [pfx]

        # same structure + rails moved → refresh pending entry/TP/SL attach; keep inventory
        refresh_pending = bool(moved and ho.mode == "none" and not plan.flatten)
        out = self.sync_plan(
            plan, self._structure, last, refresh_pending=refresh_pending
        )
        # open positions: amend attached TP/SL to new rails (not on flatten/reverse ticks)
        if ho.mode == "none" and not plan.flatten and self._structure.kind.is_tradable:
            prot = self.sync_protective(self._structure, last, force=moved)
            if prot.get("amended") or prot.get("placed_algo"):
                out["protective"] = prot
                if moved and out.get("action") in ("sync", "handover_place", None, ""):
                    out["action"] = "rails_update"
        out["rails_moved"] = moved
        out["structure"] = self._structure.to_dict()
        out["structure"]["confirmed"] = not bool(self._structure.pending_break_side)
        out["gates"] = gate.to_dict()
        if ho.mode != "none":
            out["handover"] = ho.to_dict()
        out["assist_15m"] = {
            "enabled": self.cfg.use_15m_assist,
            "confirmed": self._structure.assist_confirmed,
        }
        self._commit(out)
        return out

    def _commit(self, out: dict[str, Any]) -> None:
        self.state.last_action = str(out.get("action") or "")
        self.state.last_error = str(out.get("last_error") or "")
        self.state.updated_at = time.time()
        self.state.structure_id = self._structure.structure_id
        self.state.kind = self._structure.kind.value
        self.state.structure = self._structure.to_dict()
        if out.get("placed_now"):
            self.state.placed = list(out["placed_now"])
        self.state.save()
        snap = {k: v for k, v in out.items()}
        snap["updated_at"] = self.state.updated_at
        (_runs() / "live_structure_latest.json").write_text(
            json.dumps(snap, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )

    def run_forever(self, *, stop_flag: Optional[Callable[[], bool]] = None) -> None:
        log.info(
            "structure live start inst=%s lever=%sx full margin_usage=%s equity≈%s dry=%s poll=%ss",
            self.cfg.inst_id,
            int(LEVER_FULL),
            self.cfg.margin_usage,
            round(self._avail_equity_usdt(), 2),
            self.cfg.dry_run,
            self.cfg.poll_sec,
        )
        if not self._preflight_ok:
            self.preflight()
        while True:
            if stop_flag is not None and stop_flag():
                log.info("stop flag — exit")
                break
            try:
                out = self.tick()
                st = out.get("structure") or {}
                log.info(
                    "tick action=%s kind=%s last=%s bounds=%s-%s",
                    out.get("action"),
                    st.get("kind"),
                    out.get("last"),
                    st.get("pred_low"),
                    st.get("pred_high"),
                )
            except Exception as e:
                log.exception("tick error")
                self.state.last_error = str(e)[:300]
                self.state.updated_at = time.time()
                self.state.save()
            time.sleep(self.cfg.poll_sec)
