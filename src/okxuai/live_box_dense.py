"""Live box-dense trader for XAU-USDT-SWAP (hedge mode + TP=6)."""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .box import Box, prune_overlapping_boxes, scan_boxes
from .box_channel import apply_box_bias, scan_boxes_channel
from .box_dense import dense_ladder_plan
from .box_mtf import scan_boxes_mtf
from .box_trend import tag_trend_boxes, trend_plan
from .box_v2 import scan_boxes_v2
from .client import OkxClient
from .live_common import closed_candles_only, contracts_per_lot
from .paths import app_root

log = logging.getLogger("okxuai.live")

INST_DEFAULT = "XAU-USDT-SWAP"
CL_PREFIX = "xd"  # OKX clOrdId: alnum only, <=32
CL_OVERLAY = "xo"  # trend overlay swing orders


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cl_ord_id(side: str, px: float) -> str:
    # e.g. xdB42001 / xdS42105  (price*10 to keep tick 0.1)
    tag = "B" if side == "buy" else "S"
    return f"{CL_PREFIX}{tag}{int(round(px * 10))}"[:32]


def _load_recommend() -> dict[str, Any]:
    """Prefer overlay recommend when present; merge onto dense defaults."""
    dense_path = _runs() / "recommend_box_dense_tp6.json"
    overlay_path = _runs() / "recommend_box_overlay.json"
    rec: dict[str, Any] = {
        "detector": "v2",
        "step": 1.0,
        "lookback": 24,
        "max_width_pct": 2.5,
        "lever": 20.0,
        "max_lots": 3,
        "max_atr_ratio": 0.95,
        "take_profit": 10.0,
        "edge_frac": 0.35,
        "min_box_width": 15.0,
        "v2_level_tol": 8.0,
        "v2_min_tests": 2,
        "v2_max_er": 0.4,
        "overlay_enabled": False,
        "trend_scale": 0.5,
        "min_slope": 0.01,
        "trend_entry_frac": 0.25,
        "trend_tp_frac": 0.55,
        "sma_n": 48,
    }
    if dense_path.exists():
        try:
            rec.update(json.loads(dense_path.read_text(encoding="utf-8")).get("params") or {})
        except Exception:
            pass
    if overlay_path.exists():
        try:
            ov = json.loads(overlay_path.read_text(encoding="utf-8")).get("params") or {}
            rec.update(ov)
            if str(ov.get("strategy") or "") == "dense_trend_overlay":
                rec["overlay_enabled"] = True
                if "max_dense_lots" in ov:
                    rec["max_lots"] = int(ov["max_dense_lots"])
        except Exception:
            pass
    return rec


@dataclass
class LiveConfig:
    inst_id: str = INST_DEFAULT
    bar: str = "1H"
    td_mode: str = "cross"
    lever: float = 20.0
    step: float = 1.0
    take_profit: float = 10.0
    lookback: int = 24
    min_lookback: int = 12  # early confirm window (hours on 1H)
    max_width_pct: float = 2.5
    max_atr_ratio: float = 0.95
    max_lots: int = 3
    sz_per_lot: str = ""  # empty → auto from margin*lever/max_lots (backtest parity)
    break_buffer_pct: float = 0.02
    poll_sec: float = 20.0
    candle_limit: int = 200
    dry_run: bool = False
    max_margin_usdt: float = 300.0  # hard cap on strategy margin budget
    use_closed_bars_only: bool = True
    require_hedge: bool = True
    attach_box_sl: bool = True  # exchange-side SL at box break
    max_er: float = 0.45  # reject one-way drift boxes
    min_mid_crosses: int = 2
    max_width: float = 50.0  # XAU absolute box height (points); 0=off
    detector: str = "v2"  # v1=window | v2=swing structure
    v2_level_tol: float = 8.0
    v2_min_tests: int = 2
    v2_max_er: float = 0.40
    edge_frac: float = 0.35  # only trade lower/upper fraction of box
    min_box_width: float = 15.0  # skip thin boxes (points)
    # v2.1 prediction gates
    v2_require_reject: bool = True
    v2_min_reject: int = 1
    v2_observe_bars: int = 0
    v2_min_edge_buf: float = 0.18
    v2_max_box_atr_ratio: float = 99.0
    v2_max_recent_range_frac: float = 99.0
    # MTF (4H→1H) params when detector=mtf
    mtf_htf_level_tol: float = 16.0
    mtf_htf_min_tests: int = 2
    mtf_htf_max_er: float = 0.55
    mtf_htf_max_width_pct: float = 2.5
    mtf_htf_max_width: float = 90.0
    mtf_ltf_refine: bool = False
    mtf_edge_frac: float = 0.25  # tighter edges on wide HTF boxes
    # rising-box helpers
    channel_kinds: str = "up"  # up | down | up,down
    box_bias: str = "none"  # none | up_long | down_short | uptrend_only
    # dense + trend overlay (SMA-tagged swing on top of ladder)
    overlay_enabled: bool = True
    sma_n: int = 48
    min_slope: float = 0.01
    trend_entry_frac: float = 0.25
    trend_tp_frac: float = 0.55
    trend_scale: float = 0.5
    rail_buffer: float = 1.0


@dataclass
class LiveState:
    box_key: str = ""
    last_action: str = "init"
    last_error: str = ""
    placed: list[str] = field(default_factory=list)
    overlay_cl_ord_id: str = ""
    overlay_box_key: str = ""
    updated_at: float = 0.0

    def save(self) -> None:
        path = _runs() / "live_box_dense_state.json"
        path.write_text(
            json.dumps(
                {
                    "box_key": self.box_key,
                    "last_action": self.last_action,
                    "last_error": self.last_error,
                    "placed": self.placed,
                    "overlay_cl_ord_id": self.overlay_cl_ord_id,
                    "overlay_box_key": self.overlay_box_key,
                    "updated_at": self.updated_at,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls) -> "LiveState":
        path = _runs() / "live_box_dense_state.json"
        if path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                return cls(
                    box_key=d.get("box_key") or "",
                    last_action=d.get("last_action") or "",
                    last_error=d.get("last_error") or "",
                    placed=list(d.get("placed") or []),
                    overlay_cl_ord_id=d.get("overlay_cl_ord_id") or "",
                    overlay_box_key=d.get("overlay_box_key") or "",
                    updated_at=float(d.get("updated_at") or 0),
                )
            except Exception:
                pass
        return cls()


class LiveBoxDenseTrader:
    def __init__(self, client: OkxClient, cfg: LiveConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = LiveState.load()
        self.ct_val: float = 0.001
        self.min_sz: float = 1.0
        self.tick_sz: float = 0.1
        self._preflight_ok: bool = False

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

    def preflight(self) -> dict[str, Any]:
        """Boot checks: hedge mode, instrument, leverage, margin budget."""
        report: dict[str, Any] = {"ok": True, "checks": []}

        def _ok(name: str, detail: Any) -> None:
            report["checks"].append({"name": name, "ok": True, "detail": detail})

        def _fail(name: str, detail: Any) -> None:
            report["ok"] = False
            report["checks"].append({"name": name, "ok": False, "detail": detail})

        # account mode
        try:
            cfg = self.client.get_account_config()
            row = (cfg.get("data") or [{}])[0]
            pos_mode = row.get("posMode") or ""
            if self.cfg.require_hedge and pos_mode != "long_short_mode":
                _fail(
                    "posMode",
                    f"需要双向持仓 long_short_mode，当前={pos_mode}",
                )
            else:
                _ok("posMode", pos_mode)
            _ok("acctLv", row.get("acctLv"))
        except Exception as e:
            _fail("account_config", str(e)[:200])

        # instrument
        try:
            inst = self.client.get_instrument(self.cfg.inst_id)
            self.ct_val = float(inst.get("ctVal") or 0.001)
            self.min_sz = float(inst.get("minSz") or 1)
            self.tick_sz = float(inst.get("tickSz") or 0.1)
            max_lever = float(inst.get("lever") or 100)
            if self.cfg.lever > max_lever:
                _fail("lever", f"配置杠杆 {self.cfg.lever} > 合约上限 {max_lever}")
            else:
                _ok(
                    "instrument",
                    {
                        "ctVal": self.ct_val,
                        "minSz": self.min_sz,
                        "tickSz": self.tick_sz,
                        "maxLever": max_lever,
                    },
                )
            sz_txt = (self.cfg.sz_per_lot or "").strip()
            if sz_txt:
                sz = float(sz_txt)
                if sz < self.min_sz:
                    _fail("sz_per_lot", f"{sz} < minSz {self.min_sz}")
                else:
                    _ok("sz_per_lot", sz)
            else:
                _ok("sz_per_lot", "auto(margin*lever/max_lots)")
        except Exception as e:
            _fail("instrument", str(e)[:200])

        # balance
        try:
            bal = self.client.get_balance("USDT")
            usdt_eq = 0.0
            avail = 0.0
            total_eq = float((bal.get("data") or [{}])[0].get("totalEq") or 0)
            for d in (bal.get("data") or [{}])[0].get("details") or []:
                if d.get("ccy") == "USDT":
                    usdt_eq = float(d.get("eq") or 0)
                    avail = float(d.get("availEq") or d.get("availBal") or 0)
            if avail <= 0 and usdt_eq <= 0:
                _fail("balance", f"USDT avail={avail} eq={usdt_eq}")
            else:
                _ok(
                    "balance",
                    {"totalEq": total_eq, "usdtEq": usdt_eq, "availEq": avail},
                )
            if self.cfg.max_margin_usdt > 0 and avail + 1e-9 < min(5.0, self.cfg.max_margin_usdt * 0.05):
                _fail(
                    "margin_budget",
                    f"可用保证金过低 avail={avail:.2f} vs max_margin={self.cfg.max_margin_usdt}",
                )
            else:
                _ok("max_margin_usdt", self.cfg.max_margin_usdt)
        except Exception as e:
            _fail("balance", str(e)[:200])

        if not self.cfg.dry_run:
            try:
                self.ensure_leverage()
                _ok("set_leverage", self.cfg.lever)
            except Exception as e:
                _fail("set_leverage", str(e)[:200])

        self._preflight_ok = bool(report["ok"])
        path = _runs() / "live_preflight_latest.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        if not report["ok"]:
            raise RuntimeError(f"preflight failed: {report}")
        log.info("preflight ok: %s", report["checks"])
        return report

    def fetch_candles(self) -> list[list[str]]:
        tip = self.client.get_candles(
            self.cfg.inst_id, bar=self.cfg.bar, limit=min(300, self.cfg.candle_limit)
        )
        rows = list(reversed(tip.get("data") or []))
        if self.cfg.use_closed_bars_only:
            rows = closed_candles_only(rows, self.cfg.bar)
        return rows

    def contracts_per_lot(self, last: float) -> int:
        if (self.cfg.sz_per_lot or "").strip():
            return max(int(self.min_sz), int(float(self.cfg.sz_per_lot)))
        return contracts_per_lot(
            last=last,
            margin_usdt=self.cfg.max_margin_usdt,
            lever=self.cfg.lever,
            max_lots=max(1, int(self.cfg.max_lots)),
            ct_val=self.ct_val,
            min_sz=self.min_sz,
        )

    def max_contracts_by_margin(self, last: float) -> int:
        """Hard cap on open lots (count), not total contracts."""
        if self.cfg.max_margin_usdt <= 0 or last <= 0 or self.ct_val <= 0:
            return int(self.cfg.max_lots)
        per_lot = self.contracts_per_lot(last)
        notional_cap = self.cfg.max_margin_usdt * self.cfg.lever
        per_contract = self.ct_val * last
        if per_contract <= 0 or per_lot <= 0:
            return int(self.cfg.max_lots)
        max_by_margin = int(notional_cap // (per_contract * per_lot))
        return max(0, min(int(self.cfg.max_lots), max_by_margin))

    def effective_max_lots(self, last: float) -> int:
        return self.max_contracts_by_margin(last)

    def detect_active_box(self, candles: list[list[str]]) -> Optional[Box]:
        det = (self.cfg.detector or "v2").lower()
        if det == "mtf":
            boxes = scan_boxes_mtf(
                candles,
                htf_level_tol=self.cfg.mtf_htf_level_tol,
                htf_min_tests=self.cfg.mtf_htf_min_tests,
                htf_max_er=self.cfg.mtf_htf_max_er,
                htf_max_width_pct=self.cfg.mtf_htf_max_width_pct,
                htf_max_width=self.cfg.mtf_htf_max_width,
                htf_require_reject=True,
                htf_min_reject=1,
                htf_min_edge_buf=0.10,
                ltf_refine=self.cfg.mtf_ltf_refine,
                ltf_min_edge_buf=self.cfg.v2_min_edge_buf,
                ltf_require_reject=self.cfg.v2_require_reject,
                break_buffer_pct=self.cfg.break_buffer_pct,
            )
        elif det in ("channel", "chan", "up_channel"):
            kinds = tuple(
                k.strip()
                for k in (self.cfg.channel_kinds or "up").split(",")
                if k.strip() in ("up", "down")
            ) or ("up",)
            boxes = scan_boxes_channel(
                candles,
                kinds=kinds,
                break_buffer_pct=self.cfg.break_buffer_pct,
                min_width=max(12.0, self.cfg.min_box_width * 0.6),
                max_width=max(self.cfg.max_width, 70.0),
            )
        elif det == "v2":
            boxes = scan_boxes_v2(
                candles,
                max_width_pct=self.cfg.max_width_pct,
                max_width=self.cfg.max_width,
                max_er=self.cfg.v2_max_er,
                level_tol=self.cfg.v2_level_tol,
                min_tests_each=self.cfg.v2_min_tests,
                break_buffer_pct=self.cfg.break_buffer_pct,
                min_box_bars=8,
                require_reject=self.cfg.v2_require_reject,
                min_reject_each=self.cfg.v2_min_reject,
                observe_bars=self.cfg.v2_observe_bars,
                min_edge_buf=self.cfg.v2_min_edge_buf,
                max_box_atr_ratio=self.cfg.v2_max_box_atr_ratio,
                max_recent_range_frac=self.cfg.v2_max_recent_range_frac,
            )
        else:
            boxes = scan_boxes(
                candles,
                lookback=self.cfg.lookback,
                min_lookback=self.cfg.min_lookback,
                max_width_pct=self.cfg.max_width_pct,
                max_atr_ratio=self.cfg.max_atr_ratio,
                break_buffer_pct=self.cfg.break_buffer_pct,
                min_box_bars=8,
                cooldown_bars=4,
                max_er=self.cfg.max_er,
                min_mid_crosses=self.cfg.min_mid_crosses,
                max_width=self.cfg.max_width,
            )
        boxes = apply_box_bias(candles, boxes, self.cfg.box_bias)
        boxes = prune_overlapping_boxes(boxes)
        for b in reversed(boxes):
            if not b.broken:
                if self.cfg.min_box_width > 0 and b.width < self.cfg.min_box_width:
                    continue
                return b
        return None

    def last_price(self) -> float:
        t = self.client.get_ticker(self.cfg.inst_id)
        return float(t["data"][0]["last"])

    def box_broken_now(self, box: Box, last: float, hi: float, lo: float) -> Optional[str]:
        pad = box.width * self.cfg.break_buffer_pct
        if hi > box.high + pad or last > box.high + pad:
            return "up"
        if lo < box.low - pad or last < box.low - pad:
            return "down"
        return None

    def _strategy_pending(self, *, prefixes: tuple[str, ...] = (CL_PREFIX, CL_OVERLAY)) -> list[dict[str, Any]]:
        data = self.client.get_orders_pending(inst_type="SWAP", inst_id=self.cfg.inst_id)
        out = []
        for o in data.get("data") or []:
            cid = o.get("clOrdId") or ""
            if any(cid.startswith(p) for p in prefixes):
                out.append(o)
        return out

    def _positions(self) -> list[dict[str, Any]]:
        data = self.client.get_positions(inst_id=self.cfg.inst_id)
        rows = []
        for p in data.get("data") or []:
            if float(p.get("pos") or 0) != 0:
                rows.append(p)
        return rows

    def cancel_strategy_orders(self) -> int:
        pending = self._strategy_pending()
        if not pending:
            return 0
        if self.cfg.dry_run:
            log.info("[dry] cancel %d orders", len(pending))
            return len(pending)
        n = 0
        # batch cancel 20
        for i in range(0, len(pending), 20):
            chunk = pending[i : i + 20]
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

    def pick_levels(
        self, plan: dict[str, Any], last: float, *, max_lots: Optional[int] = None
    ) -> list[dict[str, Any]]:
        """Pick nearest entry levels up to max_lots (prefer near market)."""
        cap = int(max_lots if max_lots is not None else self.cfg.max_lots)
        buys = list(plan.get("buys") or [])
        sells = list(plan.get("sells") or [])
        buys = sorted([b for b in buys if b["entry"] <= last], key=lambda x: last - x["entry"])
        sells = sorted([s for s in sells if s["entry"] >= last], key=lambda x: x["entry"] - last)
        if not buys:
            buys = sorted(plan.get("buys") or [], key=lambda x: abs(x["entry"] - last))
        if not sells:
            sells = sorted(plan.get("sells") or [], key=lambda x: abs(x["entry"] - last))

        half = max(1, cap // 2) if cap > 0 else 0
        picked = buys[:half] + sells[: max(0, cap - min(half, len(buys)))]
        seen = set()
        out = []
        for lv in sorted(picked, key=lambda x: abs(x["entry"] - last)):
            k = (lv["side"], round(lv["entry"], 1))
            if k in seen:
                continue
            seen.add(k)
            out.append(lv)
            if len(out) >= cap:
                break
        return out

    def _attach_algo(self, side: str, tp: float, box: Box) -> list[dict[str, str]]:
        """TP=±take_profit; optional exchange SL at box break (±buffer)."""
        algo: dict[str, str] = {
            "tpTriggerPx": str(round(tp, 1)),
            "tpOrdPx": "-1",
            "tpTriggerPxType": "last",
        }
        if self.cfg.attach_box_sl:
            pad = box.width * self.cfg.break_buffer_pct
            if side == "buy":
                sl = round(box.low - pad, 1)
            else:
                sl = round(box.high + pad, 1)
            algo["slTriggerPx"] = str(sl)
            algo["slOrdPx"] = "-1"
            algo["slTriggerPxType"] = "last"
        return [algo]

    def sync_ladder(self, box: Box, last: float) -> dict[str, Any]:
        plan = dense_ladder_plan(
            box,
            step=self.cfg.step,
            take_profit=self.cfg.take_profit,
            edge_frac=(
                self.cfg.mtf_edge_frac
                if (self.cfg.detector or "").lower() == "mtf"
                else self.cfg.edge_frac
            ),
        )
        lot_cap = self.effective_max_lots(last)
        per_lot = self.contracts_per_lot(last)
        wanted = self.pick_levels(plan, last, max_lots=lot_cap)
        pending = self._strategy_pending(prefixes=(CL_PREFIX,))
        pending_by_cid = {o.get("clOrdId"): o for o in pending}
        positions = self._positions()
        open_contracts = sum(abs(float(p.get("pos") or 0)) for p in positions)
        open_lots = int(round(open_contracts / max(per_lot, 1)))

        wanted_cids = {_cl_ord_id(lv["side"], float(lv["entry"])) for lv in wanted}
        stale = [o for o in pending if (o.get("clOrdId") or "") not in wanted_cids]
        if stale and not self.cfg.dry_run:
            for i in range(0, len(stale), 20):
                chunk = stale[i : i + 20]
                body = [{"instId": self.cfg.inst_id, "ordId": o["ordId"]} for o in chunk]
                try:
                    self.client.cancel_batch(body)
                except Exception as e:
                    log.warning("cancel stale: %s", e)
        elif stale:
            log.info("[dry] cancel stale %d", len(stale))

        room = max(0, lot_cap - open_lots - (len(pending) - len(stale)))
        to_place = []
        for lv in wanted:
            cid = _cl_ord_id(lv["side"], float(lv["entry"]))
            if cid in pending_by_cid:
                continue
            if room <= 0:
                break
            side = lv["side"]
            pos_side = "long" if side == "buy" else "short"
            entry = round(float(lv["entry"]), 1)
            tp = round(float(lv["tp"]), 1)
            body = {
                "instId": self.cfg.inst_id,
                "tdMode": self.cfg.td_mode,
                "side": side,
                "posSide": pos_side,
                "ordType": "limit",
                "px": str(entry),
                "sz": str(per_lot),
                "clOrdId": cid,
                "attachAlgoOrds": self._attach_algo(side, tp, box),
            }
            to_place.append(body)
            room -= 1

        placed_ids: list[str] = []
        if to_place:
            if self.cfg.dry_run:
                log.info("[dry] place %d orders sample=%s", len(to_place), to_place[:2])
                placed_ids = [b["clOrdId"] for b in to_place]
            else:
                for i in range(0, len(to_place), 20):
                    chunk = to_place[i : i + 20]
                    try:
                        resp = self.client.place_batch(chunk)
                        for row in resp.get("data") or []:
                            if str(row.get("sCode") or "0") == "0":
                                placed_ids.append(row.get("clOrdId") or row.get("ordId") or "")
                            else:
                                log.warning("place fail: %s", row)
                    except Exception as e:
                        log.error("place_batch: %s", e)
                        for b in chunk:
                            try:
                                r = self.client.place_order(b)
                                placed_ids.append(
                                    (r.get("data") or [{}])[0].get("clOrdId") or b["clOrdId"]
                                )
                            except Exception as e2:
                                log.error("place %s: %s", b.get("clOrdId"), e2)

        return {
            "action": "sync_ladder",
            "box": box.to_dict(),
            "last": last,
            "wanted": len(wanted),
            "placed_now": len(placed_ids),
            "pending": len(self._strategy_pending())
            if not self.cfg.dry_run
            else len(pending) - len(stale) + len(to_place),
            "open_lots": open_lots,
            "contracts_per_lot": per_lot,
            "lot_cap": lot_cap,
            "max_margin_usdt": self.cfg.max_margin_usdt,
            "attach_box_sl": self.cfg.attach_box_sl,
            "plan_buys": plan.get("n_buy_orders"),
            "plan_sells": plan.get("n_sell_orders"),
            "placed_ids": placed_ids,
        }

    def sync_overlay_trend(
        self, box: Box, candles: list[list[str]], last: float
    ) -> dict[str, Any]:
        """Place/hold one SMA-tagged trend swing (xo*) without disabling dense ladder."""
        box.kind = "flat"
        tagged = tag_trend_boxes(
            candles,
            [box],
            sma_n=self.cfg.sma_n,
            min_slope=self.cfg.min_slope,
        )
        if not tagged:
            # cancel stale overlay if box lost trend tag
            ov_pending = self._strategy_pending(prefixes=(CL_OVERLAY,))
            if ov_pending:
                if self.cfg.dry_run:
                    log.info("[dry] cancel overlay %d", len(ov_pending))
                else:
                    for o in ov_pending:
                        try:
                            self.client.cancel_order(
                                self.cfg.inst_id, ord_id=o.get("ordId"), cl_ord_id=o.get("clOrdId")
                            )
                        except Exception as e:
                            log.warning("cancel overlay: %s", e)
                self.state.overlay_cl_ord_id = ""
                self.state.overlay_box_key = ""
            return {"action": "skip", "reason": "not_trend_tagged", "kind": box.kind}

        plan = trend_plan(
            box,
            entry_frac=self.cfg.trend_entry_frac,
            tp_frac=self.cfg.trend_tp_frac,
            rail_buffer=self.cfg.rail_buffer,
        )
        if not plan.get("side"):
            return {"action": "skip", "reason": "no_side"}

        key = f"{box.start_i}:{box.kind}:{round(box.low,1)}:{round(box.high,1)}"
        ov_pending = self._strategy_pending(prefixes=(CL_OVERLAY,))
        if self.state.overlay_box_key == key and (ov_pending or self.state.overlay_cl_ord_id):
            return {
                "action": "hold",
                "kind": box.kind,
                "clOrdId": self.state.overlay_cl_ord_id,
                "pending": len(ov_pending),
            }

        # new overlay for this box — cancel any old xo
        for o in ov_pending:
            if self.cfg.dry_run:
                continue
            try:
                self.client.cancel_order(
                    self.cfg.inst_id, ord_id=o.get("ordId"), cl_ord_id=o.get("clOrdId")
                )
            except Exception as e:
                log.warning("cancel old overlay: %s", e)

        side = plan["side"]
        zone = plan["entry_zone"]
        entry = float(zone[1] if side == "buy" else zone[0])
        if side == "buy" and zone[0] <= last <= zone[1]:
            entry = last
        if side == "sell" and zone[0] <= last <= zone[1]:
            entry = last
        tp = float(plan["tp"])
        pad = box.width * self.cfg.break_buffer_pct
        sl = box.low - pad if side == "buy" else box.high + pad
        base = self.contracts_per_lot(last)
        sz = max(int(self.min_sz), int(round(base * float(self.cfg.trend_scale))))
        cl = f"{CL_OVERLAY}{'B' if side == 'buy' else 'S'}{int(round(entry * 10))}"[:32]
        pos_side = "long" if side == "buy" else "short"
        body = {
            "instId": self.cfg.inst_id,
            "tdMode": self.cfg.td_mode,
            "side": side,
            "posSide": pos_side,
            "ordType": "limit",
            "px": str(round(entry, 1)),
            "sz": str(sz),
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
        if self.cfg.dry_run:
            log.info("[dry] overlay place %s", body)
            self.state.overlay_cl_ord_id = cl
            self.state.overlay_box_key = key
            return {"action": "dry_place", "kind": box.kind, "order": body}

        try:
            resp = self.client.place_order(body)
            self.state.overlay_cl_ord_id = cl
            self.state.overlay_box_key = key
            return {
                "action": "placed",
                "kind": box.kind,
                "order": {"px": entry, "tp": tp, "sl": sl, "sz": sz, "clOrdId": cl},
                "resp": str(resp)[:200],
            }
        except Exception as e:
            log.exception("overlay place failed")
            return {"action": "error", "error": str(e)[:200]}

    def tick(self) -> dict[str, Any]:
        candles = self.fetch_candles()
        if len(candles) < self.cfg.lookback + 5:
            out = {"action": "wait", "reason": "not_enough_candles", "n": len(candles)}
            self._commit(out)
            return out

        last = float(candles[-1][4])
        try:
            last = self.last_price()
        except Exception:
            pass
        hi = float(candles[-1][2])
        lo = float(candles[-1][3])

        box = self.detect_active_box(candles)
        if box is None:
            # no active box → flatten strategy exposure
            cxl = self.cancel_strategy_orders()
            flat = self.flatten_positions()
            out = {
                "action": "flat",
                "reason": "no_active_box",
                "cancelled": cxl,
                "flattened": flat,
                "last": last,
            }
            self.state.box_key = ""
            self.state.overlay_cl_ord_id = ""
            self.state.overlay_box_key = ""
            self._commit(out)
            return out

        br = self.box_broken_now(box, last, hi, lo)
        if br:
            cxl = self.cancel_strategy_orders()
            flat = self.flatten_positions()
            out = {
                "action": "stop_break",
                "break_side": br,
                "cancelled": cxl,
                "flattened": flat,
                "box": box.to_dict(),
                "last": last,
            }
            self.state.box_key = ""
            self.state.overlay_cl_ord_id = ""
            self.state.overlay_box_key = ""
            self._commit(out)
            return out

        key = f"{round(box.low,1)}_{round(box.high,1)}_{box.start_i}"
        if self.state.box_key and self.state.box_key != key:
            # living bounds expanded/shifted → rebuild ladder on new edges
            log.info(
                "living box bounds update %s → %s (init %s-%s)",
                self.state.box_key,
                key,
                getattr(box, "init_low", box.low),
                getattr(box, "init_high", box.high),
            )
            self.cancel_strategy_orders()
        self.state.box_key = key
        out = self.sync_ladder(box, last)
        out["living"] = True
        out["bounds"] = {
            "low": box.low,
            "high": box.high,
            "mid": box.mid,
            "init_low": getattr(box, "init_low", box.low),
            "init_high": getattr(box, "init_high", box.high),
        }
        if self.cfg.overlay_enabled:
            ov = self.sync_overlay_trend(box, candles, last)
            out["overlay"] = ov
        else:
            out["overlay"] = {"action": "disabled"}
        self._commit(out)
        return out

    def _commit(self, out: dict[str, Any]) -> None:
        self.state.last_action = out.get("action") or ""
        self.state.last_error = ""
        self.state.updated_at = time.time()
        if out.get("placed_ids"):
            self.state.placed = list(out["placed_ids"])
        self.state.save()
        snap = {k: v for k, v in out.items() if k != "placed_ids"}
        (_runs() / "live_box_dense_latest.json").write_text(
            json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def run_forever(self, *, stop_flag: Optional[Callable[[], bool]] = None) -> None:
        log.info(
            "live start inst=%s lever=%s max_lots=%s tp=%s margin_cap=%s overlay=%s sl=%s dry=%s poll=%ss",
            self.cfg.inst_id,
            self.cfg.lever,
            self.cfg.max_lots,
            self.cfg.take_profit,
            self.cfg.max_margin_usdt,
            self.cfg.overlay_enabled,
            self.cfg.attach_box_sl,
            self.cfg.dry_run,
            self.cfg.poll_sec,
        )
        if not self._preflight_ok:
            self.preflight()
        while True:
            if stop_flag is not None and stop_flag():
                log.info("stop flag set — exiting loop")
                break
            try:
                out = self.tick()
                log.info(
                    "tick action=%s last=%s detail=%s",
                    out.get("action"),
                    out.get("last"),
                    {
                        k: out[k]
                        for k in out
                        if k
                        in (
                            "reason",
                            "break_side",
                            "wanted",
                            "placed_now",
                            "pending",
                            "open_lots",
                            "lot_cap",
                            "cancelled",
                            "flattened",
                        )
                    },
                )
            except Exception as e:
                log.exception("tick error")
                self.state.last_error = str(e)[:300]
                self.state.updated_at = time.time()
                self.state.save()
            time.sleep(self.cfg.poll_sec)


def config_from_recommend(**overrides: Any) -> LiveConfig:
    rec = _load_recommend()
    cfg = LiveConfig(
        lever=float(rec.get("lever") or 20),
        step=float(rec.get("step") or 1),
        take_profit=float(rec.get("take_profit") or 10),
        lookback=int(rec.get("lookback") or 24),
        min_lookback=int(rec.get("min_lookback") or max(8, int(rec.get("lookback") or 24) // 2)),
        max_width_pct=float(rec.get("max_width_pct") or 2.5),
        max_atr_ratio=float(rec.get("max_atr_ratio") or 0.95),
        max_lots=int(rec.get("max_lots") or 3),
        max_er=float(rec.get("max_er") or 0.45),
        min_mid_crosses=int(rec.get("min_mid_crosses") or 2),
        max_width=float(rec.get("max_width") or 50.0),
        detector=str(rec.get("detector") or os.environ.get("BOX_DETECTOR") or "v2"),
        v2_level_tol=float(rec.get("v2_level_tol") or 8.0),
        v2_min_tests=int(rec.get("v2_min_tests") or 2),
        v2_max_er=float(rec.get("v2_max_er") or 0.40),
        edge_frac=float(rec.get("edge_frac") or 0.35),
        min_box_width=float(rec.get("min_box_width") or 15.0),
        v2_require_reject=bool(rec.get("v2_require_reject", True)),
        v2_min_reject=int(rec.get("v2_min_reject") or 1),
        v2_observe_bars=int(rec.get("v2_observe_bars") or 0),
        v2_min_edge_buf=float(rec.get("v2_min_edge_buf") or 0.18),
        v2_max_box_atr_ratio=float(rec.get("v2_max_box_atr_ratio") or 99.0),
        v2_max_recent_range_frac=float(rec.get("v2_max_recent_range_frac") or 99.0),
        mtf_htf_level_tol=float(rec.get("mtf_htf_level_tol") or 16.0),
        mtf_htf_min_tests=int(rec.get("mtf_htf_min_tests") or 2),
        mtf_htf_max_er=float(rec.get("mtf_htf_max_er") or 0.55),
        mtf_htf_max_width_pct=float(rec.get("mtf_htf_max_width_pct") or 2.5),
        mtf_htf_max_width=float(rec.get("mtf_htf_max_width") or 90.0),
        mtf_ltf_refine=bool(rec.get("mtf_ltf_refine", False)),
        mtf_edge_frac=float(rec.get("mtf_edge_frac") or 0.25),
        channel_kinds=str(rec.get("channel_kinds") or "up"),
        box_bias=str(rec.get("box_bias") or os.environ.get("BOX_BIAS") or "none"),
        overlay_enabled=bool(rec.get("overlay_enabled", True)),
        sma_n=int(rec.get("sma_n") or 48),
        min_slope=float(rec.get("min_slope") or 0.01),
        trend_entry_frac=float(rec.get("trend_entry_frac") or 0.25),
        trend_tp_frac=float(rec.get("trend_tp_frac") or 0.55),
        trend_scale=float(rec.get("trend_scale") or 0.5),
        rail_buffer=float(rec.get("rail_buffer") or 1.0),
        max_margin_usdt=float(rec.get("margin") or rec.get("max_margin_usdt") or 300.0),
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    return cfg
