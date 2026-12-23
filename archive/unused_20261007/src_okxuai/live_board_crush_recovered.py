"""Live BJ board crush (F + TP3% / SL10%).

Entry: short Top-N open24 losers (USDT-SWAP). Default **anytime** mode: every
BJ hour within the entry window (not only 00/01), up to ``max_slots`` concurrent
legs. Legacy dual-hour via anytime_board=false + bj_hours=(0,1).
Filters: dispersion / vol / abs-ret / deny / funding / cool.
Exit: exchange TP+SL OCO, max-hold, or next same-hour board (~24h).
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .client import OkxClient
from .history import ensure_candles
from .live_common import contracts_per_lot
from .paths import app_root

log = logging.getLogger("okxuai.live_board_crush")
BJ = timezone(timedelta(hours=8))
PREFIX = "bc"  # clOrdId prefix
PUBLIC = (os.getenv("OKX_BASE_URL") or "https://www.okx.com").rstrip("/")
# After open, OKX pos can lag — do not drop legs / lock session / flatten orphans yet
_POS_SYNC_GRACE_SEC = 120.0


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_account_id(account_id: str) -> str:
    s = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(account_id).strip())
    return s[:64] or "default"


def account_state_key(account_id: str) -> str:
    """Normalized state-dir key; empty id → '_root' (runs/)."""
    if not (account_id or "").strip():
        return "_root"
    return _safe_account_id(account_id)


def assert_unique_account_state_dirs(account_ids: list[str]) -> None:
    """Refuse boot if two env stems map to the same runs/accounts/<safe>/ path."""
    seen: dict[str, str] = {}
    for aid in account_ids:
        key = account_state_key(aid)
        label = aid or "default"
        prev = seen.get(key)
        if prev is not None:
            if key == "_root":
                raise SystemExit(f"账号状态目录冲突：「{prev}」与「{label}」都使用根 runs/")
            raise SystemExit(
                f"账号状态目录冲突：「{prev}」与「{label}」都映射到 "
                f"runs/accounts/{key}/ — 请改名（避免 + 等特殊字符被清洗成相同 id）"
            )
        seen[key] = label


def account_runs_dir(account_id: str = "") -> Path:
    """Per-account state dir under runs/accounts/<id>/; empty id → runs/."""
    base = _runs()
    if not (account_id or "").strip():
        return base
    p = base / "accounts" / _safe_account_id(account_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    path = _runs() / "recommend_F_sl10.json"
    defaults: dict[str, Any] = {
        "name": "F_anytime_8slot_tp3_sl10",
        "sl": 0.10,
        "tp": 0.03,
        "top_n": 3,
        "lever": 5.0,
        "anytime_board": True,
        "max_slots": 8,
        "max_hold_h": 18,
        "no_entry_window": True,
        "equity0": 500.0,
        "gates": {
            "kinds_allow": ["crush_short_lose"],
            "bj_hour_allow": list(range(24)),
            "min_disp": 0.08,
            "min_vol": 20e6,
            "min_abs_ret": 0.03,
            "max_abs_ret": 0.30,
            "skip_btc_up": False,
        },
        "live_cfg": {},
    }
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            defaults.update({k: raw[k] for k in raw if k != "windows"})
            live = raw.get("live_cfg") or {}
            defaults.update(live)
            if raw.get("gates"):
                defaults["gates"] = raw["gates"]
        except Exception as e:
            log.warning("load recommend_F_sl10 failed: %s", e)
    return defaults


@dataclass
class LiveBoardConfig:
    bj_hours: tuple[int, ...] = tuple(range(24))
    top_n: int = 3
    lever: float = 5.0
    sl_pct: float = 0.10
    # Price take-profit for short (0 = disabled). 0.03 = exit when last <= entry*0.97
    tp_pct: float = 0.03
    # True: every BJ hour (within entry_window); False: only bj_hours
    anytime_board: bool = True
    # Max concurrent short legs (sizing divisor when anytime / always for slot budget)
    max_slots: int = 8
    min_disp: float = 0.08
    min_vol: float = 20e6
    min_abs_ret: float = 0.03
    max_abs_ret: float = 0.30
    skip_btc_up: bool = False
    seed_equity: float = 500.0
    max_margin_usdt: float = 500.0  # screenshot F@5x/500U ceiling per entry
    td_mode: str = "cross"
    poll_sec: float = 30.0
    entry_window_sec: int = 8 * 60  # open within 8min after BJ hour
    # True: ignore 8min gate + session_done; refill free slots any time in the hour (TP后再开)
    no_entry_window: bool = False
    universe_n: int = 40
    # When deny_skip: rank liquid USDT-SWAP via tickers (full market), not cached 25
    deny_universe_n: int = 250
    dry_run: bool = False
    require_hedge: bool = True
    max_hold_sec: float = 18 * 3600  # hard flat after hold (before ~24h same-hour)
    # Cool-off: avg SL-leg fraction of last 5 completed boards >= threshold → skip
    cool_enabled: bool = False
    cool_past5_sl: float = 0.40
    # After a per-leg stop-loss, block re-entry on that inst for this many seconds
    sl_inst_cool_enabled: bool = True
    sl_inst_cool_sec: float = 3600.0
    # Skip short leg when next/current funding rate is below this (e.g. -0.1%)
    funding_filter_enabled: bool = False
    funding_min_rate: float = -0.001
    # Near settlement, if next rate <= this (shorts pay), open a long hedge (may exceed 6 slots)
    funding_hedge_enabled: bool = True
    funding_hedge_max_rate: float = -0.001
    funding_hedge_lead_sec: float = 600.0
    funding_hedge_max_lever: float = 20.0
    # Full-board rank, skip WF deny list at entry (deny_skip)
    deny_skip_enabled: bool = False
    deny_file: str = "universe_wf_deny.json"
    # If True: keep walking losers after raw TopN until top_n legs pass gates
    walk_down_fill: bool = False
    # Multi-account: namespaces state/latest under runs/accounts/<id>/
    account_id: str = ""


@dataclass
class LegState:
    inst_id: str
    cl_ord_id: str
    entry: float
    sl: float
    sz: int
    opened_ts: float
    session_key: str
    tp: float = 0.0


@dataclass
class LiveBoardState:
    last_action: str = "init"
    last_error: str = ""
    last_session_key: str = ""
    open_legs: list[dict[str, Any]] = field(default_factory=list)
    sessions_done: list[str] = field(default_factory=list)
    # completed board outcomes: {session, n_legs, n_sl, sl_frac, ts, shadow}
    session_sl_history: list[dict[str, Any]] = field(default_factory=list)
    # in-flight boards waiting for all legs to resolve
    session_track: dict[str, Any] = field(default_factory=dict)
    # inst_id -> unix ts until which new entry is blocked after SL
    sl_inst_cool_until: dict[str, float] = field(default_factory=dict)
    # funding long-hedges: inst -> {sz, settle_ts, orig_lever, boosted_lever, opened_ts}
    funding_hedges: dict[str, Any] = field(default_factory=dict)


def config_from_recommend(**overrides: Any) -> LiveBoardConfig:
    r = _load_recommend()
    g = r.get("gates") or {}
    hours = g.get("bj_hour_allow") or [0, 1]
    # 0 → compound on live equity (no hard margin cap). Positive = optional ceiling.
    try:
        max_mgn = float(r["max_margin_usdt"]) if "max_margin_usdt" in r else 0.0
    except Exception:
        max_mgn = 0.0
    if max_mgn < 0:
        max_mgn = 0.0
    cool = r.get("cool") or {}
    fund = r.get("funding_filter") or {}
    deny = r.get("deny_skip") or {}
    sl_cool = r.get("sl_inst_cool") or {}
    walk = r.get("walk_down") or {}
    anytime = bool(
        r["anytime_board"]
        if "anytime_board" in r
        else r.get("anytime", True)
    )
    no_win = bool(
        r["no_entry_window"]
        if "no_entry_window" in r
        else r.get("no_window", False)
    )
    max_slots = int(r.get("max_slots") or 8)
    if max_slots < 1:
        max_slots = 1
    try:
        if r.get("max_hold_sec") is not None:
            max_hold_sec = float(r["max_hold_sec"])
        elif r.get("max_hold_h") is not None:
            max_hold_sec = float(r["max_hold_h"]) * 3600.0
        else:
            max_hold_sec = 18.0 * 3600.0
    except Exception:
        max_hold_sec = 18.0 * 3600.0
    if max_hold_sec < 3600.0:
        max_hold_sec = 3600.0
    if anytime:
        hours = list(range(24))
    else:
        hours = g.get("bj_hour_allow") or r.get("bj_hours") or [0, 1]
    try:
        entry_win = int(r.get("entry_window_sec") if r.get("entry_window_sec") is not None else 8 * 60)
    except Exception:
        entry_win = 8 * 60
    if no_win:
        entry_win = 3600
    if "walk_down_fill" in g:
        walk_down = bool(g.get("walk_down_fill"))
    elif "enabled" in walk:
        walk_down = bool(walk["enabled"])
    else:
        walk_down = bool(r.get("walk_down_fill", False))
    cfg = LiveBoardConfig(
        bj_hours=tuple(int(h) for h in hours),
        top_n=int(r.get("top_n") or 3),
        lever=float(r.get("lever") or 2.0),
        sl_pct=float(r.get("sl") or 0.10),
        tp_pct=float(
            r["tp"]
            if r.get("tp") is not None
            else r.get("tp_pct")
            if r.get("tp_pct") is not None
            else 0.03
        ),
        anytime_board=anytime,
        max_slots=max_slots,
        max_hold_sec=max_hold_sec,
        entry_window_sec=entry_win,
        no_entry_window=no_win,
        min_disp=float(g.get("min_disp") or 0.08),
        min_vol=float(g.get("min_vol") or 20e6),
        min_abs_ret=float(g.get("min_abs_ret") or 0.03),
        max_abs_ret=float(g.get("max_abs_ret") or 0.30),
        skip_btc_up=bool(g.get("skip_btc_up", False)),
        seed_equity=float(r.get("seed_equity") or r.get("equity0") or 500.0),
        max_margin_usdt=max_mgn,
        poll_sec=float(r.get("poll_sec") or 30.0),
        dry_run=bool(r.get("dry_run", False)),
        cool_enabled=bool(cool["enabled"]) if "enabled" in cool else bool(r.get("cool_enabled", False)),
        cool_past5_sl=float(
            cool.get("past5_sl")
            if cool.get("past5_sl") is not None
            else r.get("cool_past5_sl", 0.40)
        ),
        sl_inst_cool_enabled=bool(sl_cool["enabled"])
        if "enabled" in sl_cool
        else bool(r.get("sl_inst_cool_enabled", True)),
        sl_inst_cool_sec=float(
            sl_cool.get("sec")
            if sl_cool.get("sec") is not None
            else r.get("sl_inst_cool_sec", 3600.0)
        ),
        funding_filter_enabled=bool(fund["enabled"])
        if "enabled" in fund
        else bool(r.get("funding_filter_enabled", False)),
        funding_min_rate=float(
            fund.get("min_rate")
            if fund.get("min_rate") is not None
            else r.get("funding_min_rate", -0.001)
        ),
        funding_hedge_enabled=bool(fund["hedge_enabled"])
        if "hedge_enabled" in fund
        else bool(r.get("funding_hedge_enabled", True)),
        funding_hedge_max_rate=float(
            fund.get("hedge_max_rate")
            if fund.get("hedge_max_rate") is not None
            else r.get("funding_hedge_max_rate", -0.001)
        ),
        funding_hedge_lead_sec=float(
            fund.get("hedge_lead_sec")
            if fund.get("hedge_lead_sec") is not None
            else r.get("funding_hedge_lead_sec", 600.0)
        ),
        funding_hedge_max_lever=float(
            fund.get("hedge_max_lever")
            if fund.get("hedge_max_lever") is not None
            else r.get("funding_hedge_max_lever", 20.0)
        ),
        deny_skip_enabled=bool(deny["enabled"])
        if "enabled" in deny
        else bool(r.get("deny_skip_enabled", False)),
        deny_file=str(
            deny.get("file")
            or r.get("deny_file")
            or "universe_wf_deny.json"
        ),
        deny_universe_n=int(
            deny.get("universe_n")
            or r.get("deny_universe_n")
            or 250
        ),
        walk_down_fill=walk_down,
    )
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    if bool(cfg.anytime_board):
        cfg.bj_hours = tuple(range(24))
    if bool(cfg.no_entry_window):
        cfg.entry_window_sec = max(int(cfg.entry_window_sec or 0), 3600)
    if int(cfg.max_slots) < 1:
        cfg.max_slots = 1
    return cfg


class LiveBoardCrushTrader:
    def __init__(self, client: OkxClient, cfg: LiveBoardConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.state = LiveBoardState()
        self._pos_mode: str = "net_mode"
        self._pos_mode_ok: bool = False  # True after at least one successful account config
        self._inst_cache: dict[str, dict[str, Any]] = {}
        self._deny_cache: Optional[set[str]] = None
        self._deny_mtime: float = -1.0
        # Per-account env (multi runner); falls back to process os.environ
        self._env_overrides: dict[str, str] = {}
        self._load_state()

    def _deny_set(self) -> set[str]:
        """WF deny list (instIds). Reload when file mtime changes."""
        if not self.cfg.deny_skip_enabled:
            return set()
        from .paths import resource_path

        name = str(self.cfg.deny_file or "universe_wf_deny.json")
        path = _runs() / name
        if not path.exists():
            alt = resource_path("runs", name)
            if alt.exists():
                path = alt
        try:
            mtime = path.stat().st_mtime if path.exists() else -1.0
        except Exception:
            mtime = -1.0
        if self._deny_cache is not None and mtime == self._deny_mtime:
            return self._deny_cache
        out: set[str] = set()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                for x in raw.get("instruments") or []:
                    s = str(x).strip()
                    if s:
                        out.add(s)
                for b in raw.get("bases") or []:
                    b = str(b).strip().upper()
                    if b and "-" not in b:
                        out.add(f"{b}-USDT-SWAP")
            except Exception as e:
                log.warning("load deny file %s failed: %s", path, e)
        else:
            log.warning("deny file missing: %s (deny_skip noop)", path)
        self._deny_cache = out
        self._deny_mtime = mtime
        if out:
            log.info("deny_skip loaded n=%d from %s", len(out), path.name)
        return out

    def _state_path(self) -> Path:
        name = "live_board_crush_dry_state.json" if self.cfg.dry_run else "live_board_crush_state.json"
        return account_runs_dir(self.cfg.account_id) / name

    def _latest_path(self) -> Path:
        name = "live_board_crush_dry_latest.json" if self.cfg.dry_run else "live_board_crush_latest.json"
        return account_runs_dir(self.cfg.account_id) / name

    def _load_state(self) -> None:
        p = self._state_path()
        if not p.exists():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("state root is not an object")
            self.state = LiveBoardState(
                last_action=str(raw.get("last_action") or "init"),
                last_error=str(raw.get("last_error") or ""),
                last_session_key=str(raw.get("last_session_key") or ""),
                open_legs=list(raw.get("open_legs") or []),
                sessions_done=list(raw.get("sessions_done") or [])[-60:],
                session_sl_history=list(raw.get("session_sl_history") or [])[-80:],
                session_track=dict(raw.get("session_track") or {}),
                sl_inst_cool_until={
                    str(k): float(v)
                    for k, v in dict(raw.get("sl_inst_cool_until") or {}).items()
                    if v is not None
                },
                funding_hedges=dict(raw.get("funding_hedges") or {}),
            )
        except Exception as e:
            # Fail closed: empty init would treat real positions as foreign and flatten
            raise RuntimeError(
                f"无法读取实盘状态 {p}（{e}）。请修复/恢复该文件后再启动，"
                "勿直接清空以免误平交易所仓位。"
            ) from e

    def _save_state(self) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(self.state), ensure_ascii=False, indent=2)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)

    def _commit(self, out: dict[str, Any]) -> None:
        self._save_state()
        latest = self._latest_path()
        latest.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(out, ensure_ascii=False, indent=2)
        tmp = latest.with_suffix(latest.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, latest)

    def _equity(self) -> float:
        try:
            bal = self.client.get_balance("USDT")
            for d in bal.get("data") or []:
                te = d.get("totalEq")
                if te not in (None, ""):
                    eq = float(te)
                    self._last_equity = eq
                    return eq
                for det in d.get("details") or []:
                    if det.get("ccy") == "USDT":
                        eq = float(det.get("eq") or det.get("availEq") or 0)
                        self._last_equity = eq
                        return eq
        except Exception as e:
            log.warning("equity: %s", e)
        # Network blip → do not treat as empty account (avoids false wait_funds).
        prev = float(getattr(self, "_last_equity", 0.0) or 0.0)
        if prev > 0:
            return prev
        return 0.0

    def _avail_usdt(self) -> float:
        """Free USDT margin (availEq). Returns -1 if lookup failed (do not size as equity)."""
        try:
            bal = self.client.get_balance("USDT")
            for d in bal.get("data") or []:
                for det in d.get("details") or []:
                    if det.get("ccy") != "USDT":
                        continue
                    for key in ("availEq", "availBal"):
                        raw = det.get(key)
                        if raw not in (None, ""):
                            return max(0.0, float(raw))
                for key in ("availEq",):
                    raw = d.get(key)
                    if raw not in (None, ""):
                        return max(0.0, float(raw))
        except Exception as e:
            log.warning("avail_usdt: %s", e)
        return -1.0

    def _refresh_account_mode(self) -> bool:
        """Refresh posMode. True if we have a usable mode (fresh or last-known OK)."""
        try:
            cfg = self.client.get_account_config()
            row = (cfg.get("data") or [{}])[0]
            self._pos_mode = str(row.get("posMode") or "net_mode")
            self._pos_mode_ok = True
            return True
        except Exception as e:
            log.warning("account config: %s", e)
            # Keep last good mode; refuse trading paths if never succeeded
            return bool(self._pos_mode_ok)

    def preflight(self) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []
        self._refresh_account_mode()
        eq = self._equity()
        ok_eq = eq >= 50.0
        checks.append(
            {
                "name": "equity",
                "ok": ok_eq,
                "detail": eq,
                "hint": "建议≥500U（回测口径）；低于50U拒绝开仓",
            }
        )
        hedge_ok = (not self.cfg.require_hedge) or self._pos_mode == "long_short_mode"
        checks.append(
            {
                "name": "pos_mode",
                "ok": hedge_ok,
                "detail": self._pos_mode,
                "hint": "需双向持仓 long_short_mode",
            }
        )
        try:
            self.client.set_leverage(
                {
                    "instId": "BTC-USDT-SWAP",
                    "lever": str(int(self.cfg.lever)),
                    "mgnMode": self.cfg.td_mode,
                }
            )
            checks.append({"name": "set_lever_probe", "ok": True, "detail": self.cfg.lever})
        except Exception as e:
            checks.append({"name": "set_lever_probe", "ok": False, "detail": str(e)[:160]})
        path = _runs() / "live_board_crush_preflight.json"
        path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
        (_runs() / "live_preflight_latest.json").write_text(
            json.dumps({"strategy": "board_crush_F_sl10", "checks": checks}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        for c in checks:
            log.info("preflight %s ok=%s detail=%s", c["name"], c["ok"], c.get("detail"))
        return checks

    def preflight_failed(self, checks: Optional[list[dict[str, Any]]] = None) -> Optional[str]:
        """Return human-readable blocker, or None if live may proceed."""
        rows = checks if checks is not None else self.preflight()
        for name, msg in (
            ("equity", "权益过低(<50U)"),
            ("pos_mode", "需 OKX 双向持仓 long_short_mode"),
        ):
            row = next((c for c in rows if c.get("name") == name), None)
            if row and not row.get("ok"):
                detail = row.get("detail")
                return f"{msg}: {detail}"
        lev = next((c for c in rows if c.get("name") == "set_lever_probe"), None)
        if lev and not lev.get("ok"):
            return f"设杠杆失败: {lev.get('detail')}"
        return None

    def _public_get(
        self,
        path: str,
        params: dict | None = None,
        *,
        retries: int = 4,
        timeout: float = 20.0,
    ) -> dict:
        # Prefer client session (retries + trust_env=False); fallback raw requests
        try:
            return self.client.request(
                "GET", path, params=params or {}, auth=False, retries=retries
            )
        except Exception:
            last: Exception | None = None
            for i in range(max(1, retries)):
                try:
                    sess = requests.Session()
                    sess.trust_env = False
                    r = sess.get(
                        f"{PUBLIC}{path}",
                        params=params or {},
                        timeout=timeout,
                    )
                    r.raise_for_status()
                    j = r.json()
                    if str(j.get("code")) != "0":
                        raise RuntimeError(j)
                    return j
                except Exception as e:
                    last = e
                    time.sleep(0.25 * (i + 1))
            raise RuntimeError(f"public_get failed: {last}")

    def _universe(self) -> list[str]:
        """Liquid USDT-SWAP pool for ranking.

        Anytime / deny modes: full-market Top-N by vol (aligned with open24 BT).
        Legacy dual-hour only: optional cached small universe.
        """
        n_full = int(self.cfg.deny_universe_n or 250)
        if bool(self.cfg.anytime_board) or bool(self.cfg.deny_skip_enabled):
            return self._universe_liquid(n=n_full)
        prev = _runs() / "backtest_board_bj_hour.json"
        uni: list[str] = []
        if prev.exists():
            try:
                uni = list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])
            except Exception:
                uni = []
        if len(uni) >= 12:
            return uni[: self.cfg.universe_n]
        return self._universe_liquid(n=self.cfg.universe_n)

    def _universe_liquid(self, n: int) -> list[str]:
        tickers = self._public_get("/api/v5/market/tickers", {"instType": "SWAP"}).get("data") or []
        rows = []
        for t in tickers:
            inst = str(t.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            base = inst.split("-")[0]
            if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")):
                continue
            try:
                vol = float(t.get("volCcy24h") or 0)
                last = float(t.get("last") or 0)
            except Exception:
                continue
            if last <= 0 or vol < self.cfg.min_vol:
                continue
            rows.append((vol, inst))
        rows.sort(reverse=True)
        return [i for _, i in rows[: max(int(n), 12)]]

    def _snap_board_fast(self) -> dict[str, Any]:
        """One-shot tickers board. Uses open24h→last (live↔BT parity)."""
        uni = set(self._universe())
        # always include majors for btc/eth gates
        uni.update({"BTC-USDT-SWAP", "ETH-USDT-SWAP"})
        tickers = self._public_get(
            "/api/v5/market/tickers",
            {"instType": "SWAP"},
            retries=2,
            timeout=8.0,
        ).get("data") or []
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        px: dict[str, float] = {}
        for t in tickers:
            inst = str(t.get("instId") or "")
            if inst not in uni:
                continue
            try:
                last = float(t.get("last") or 0)
                open24 = float(t.get("open24h") or t.get("sodUtc0") or 0)
                vol = float(t.get("volCcy24h") or 0)
            except Exception:
                continue
            if last <= 0 or open24 <= 0 or vol < self.cfg.min_vol:
                continue
            rets[inst] = last / open24 - 1.0
            vols[inst] = vol
            px[inst] = last
        return {"rets": rets, "vols": vols, "px": px, "source": "tickers_open24"}

    def _snap_board(self, *, fast: bool = False) -> dict[str, Any]:
        """Build live board.

        Anytime (and deny) entry: ticker last/open24h on liquid Top-N — same causal
        rank as backtests. Legacy dual-hour may still use 1H close path.
        """
        use_ticker = (
            bool(fast)
            or bool(self.cfg.anytime_board)
            or bool(self.cfg.deny_skip_enabled)
        )
        if use_ticker:
            board = dict(self._snap_board_fast())
            board["source"] = "tickers_open24_full_market"
            board["deny_filter"] = bool(self.cfg.deny_skip_enabled)
            return board
        uni = self._universe()
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        px: dict[str, float] = {}
        try:
            tmap = {
                str(t.get("instId")): t
                for t in (
                    self._public_get("/api/v5/market/tickers", {"instType": "SWAP"}).get("data")
                    or []
                )
            }
        except Exception:
            tmap = {}
        for inst in uni:
            try:
                rows = ensure_candles(inst, "1H", limit=48, refresh_tip=False)
                if len(rows) < 25:
                    continue
                c_now = float(rows[-1][4])
                c_prev = float(rows[-25][4])  # ~24h ago
                if c_prev <= 0 or c_now <= 0:
                    continue
                tk = tmap.get(inst) or {}
                last = float(tk.get("last") or c_now)
                vol = float(tk.get("volCcy24h") or 0)
                if vol < self.cfg.min_vol:
                    continue
                rets[inst] = c_now / c_prev - 1.0
                vols[inst] = vol
                px[inst] = last
            except Exception as e:
                log.debug("board skip %s: %s", inst, e)
                continue
        return {"rets": rets, "vols": vols, "px": px, "source": "1H"}

    def _funding_rate(self, inst_id: str) -> Optional[float]:
        meta = self._funding_meta(inst_id)
        if not meta:
            return None
        return meta.get("rate")

    def _funding_meta(self, inst_id: str) -> Optional[dict[str, Any]]:
        """Funding rate + settle time for the *imminent* collection.

        OKX ``current_period`` contracts leave ``nextFundingRate`` empty; the live
        rate that will be paid at the next collection is ``fundingRate`` at
        ``fundingTime``. Using ``nextFundingTime`` (often +4h/+8h) made the
        hedge window never fire.
        """
        try:
            data = (
                self._public_get(
                    "/api/v5/public/funding-rate",
                    {"instId": inst_id},
                    retries=2,
                    timeout=8.0,
                ).get("data")
                or []
            )
            if not data:
                return None
            row = data[0]

            def _fnum(key: str) -> Optional[float]:
                v = row.get(key)
                if v in (None, ""):
                    return None
                try:
                    return float(v)
                except Exception:
                    return None

            def _fts(key: str) -> float:
                v = _fnum(key)
                return float(v) / 1000.0 if v and v > 1e12 else float(v or 0)

            fr = _fnum("fundingRate")
            nr = _fnum("nextFundingRate")
            ft = _fts("fundingTime")
            nt = _fts("nextFundingTime")
            method = str(row.get("method") or "")
            sett_state = str(row.get("settState") or "").lower()
            now = time.time()

            rate: Optional[float] = None
            settle_ts = 0.0
            source = ""

            # Prefer the next collection that is still ahead of now.
            # current_period: fundingRate → fundingTime (nextFundingRate usually blank)
            if ft > now + 1.0 and fr is not None:
                rate, settle_ts, source = fr, ft, "fundingRate@fundingTime"
            elif nr is not None and nt > now + 1.0:
                rate, settle_ts, source = nr, nt, "nextFundingRate@nextFundingTime"
            elif fr is not None and nt > now + 1.0:
                # Rare fallback: rate already rolling into the following window
                rate, settle_ts, source = fr, nt, "fundingRate@nextFundingTime"
            elif fr is not None and ft > 0:
                rate, settle_ts, source = fr, ft, "fundingRate@fundingTime_past"

            if rate is None:
                return None
            return {
                "rate": rate,
                "settle_ts": settle_ts,
                "method": method,
                "sett_state": sett_state,
                "source": source,
                "raw": row,
            }
        except Exception as e:
            log.warning("funding-rate %s: %s", inst_id, e)
            return None

    def _hedge_insts(self) -> set[str]:
        return {str(k) for k in (self.state.funding_hedges or {}) if k}

    def _short_sz_local(self, inst_id: str) -> float:
        return sum(
            float(x.get("sz") or 0)
            for x in self.state.open_legs
            if str(x.get("inst_id") or "") == inst_id
        )

    def _unwind_funding_hedge(self, inst_id: str, *, reason: str) -> None:
        row = (self.state.funding_hedges or {}).get(inst_id) or {}
        orig = float(row.get("orig_lever") or self.cfg.lever)
        log.info("funding hedge unwind %s reason=%s", inst_id, reason)
        flat = True
        if not self.cfg.dry_run:
            try:
                kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
                if self._pos_mode == "long_short_mode":
                    kwargs["pos_side"] = "long"
                self.client.close_position(inst_id, **kwargs)
            except Exception as e:
                log.error("funding hedge close long %s: %s", inst_id, e)
                flat = False
            # Confirm long side gone before dropping hedge protection
            try:
                expos = self._swap_exposures().get(inst_id) or {}
                if float(expos.get("long") or 0) > 1e-9:
                    flat = False
                    log.warning(
                        "funding hedge %s long still open after close — keep record",
                        inst_id,
                    )
            except Exception:
                pass
            if flat:
                self._set_lever(inst_id, lever=orig, pos_side="short")
        if flat or self.cfg.dry_run:
            self.state.funding_hedges.pop(inst_id, None)
        else:
            # Keep protecting from foreign-flatten; retry next tick
            row["unwind_fail_ts"] = time.time()
            self.state.funding_hedges[inst_id] = row

    def _open_funding_hedge(self, inst_id: str, sz: float, settle_ts: float, rate: float) -> bool:
        if sz <= 0:
            return False
        orig = float(self.cfg.lever)
        max_lv = max(orig, float(self.cfg.funding_hedge_max_lever or 20))
        boosted = orig
        if not self.cfg.dry_run:
            avail = self._avail_usdt()
            last = 0.0
            try:
                t = self._public_get(
                    "/api/v5/market/ticker", {"instId": inst_id}, retries=1, timeout=6.0
                )
                last = float(((t.get("data") or [{}])[0].get("last") or 0))
            except Exception:
                last = 0.0
            need = 0.0
            if last > 0 and orig > 0:
                ct = float(self._inst_meta(inst_id).get("ctVal") or 1)
                need = (sz * last * ct) / orig * 1.05
            if avail >= 0 and need > 0 and avail < need:
                boosted = min(max_lv, max(orig * 2, orig + 5))
                log.warning(
                    "funding hedge boost lever %s %.0fx -> %.0fx avail=%.2f need≈%.2f",
                    inst_id,
                    orig,
                    boosted,
                    avail,
                    need,
                )
                self._set_lever(inst_id, lever=boosted, pos_side="short")
            self._set_lever(inst_id, lever=boosted, pos_side="long")
            cid = self._new_cl_ord_id(f"fh{inst_id.split('-')[0][:6]}")
            body: dict[str, Any] = {
                "instId": inst_id,
                "tdMode": self.cfg.td_mode,
                "side": "buy",
                "ordType": "market",
                "sz": str(int(sz) if sz >= 1 else sz),
                "clOrdId": cid,
            }
            if self._pos_mode == "long_short_mode":
                body["posSide"] = "long"
            try:
                resp = self.client.place_order(body)
                row = (resp.get("data") or [{}])[0]
                if str(row.get("sCode") or "0") != "0":
                    log.error("funding hedge place %s %s", inst_id, row)
                    self._set_lever(inst_id, lever=orig, pos_side="short")
                    return False
            except Exception as e:
                log.error("funding hedge place %s: %s", inst_id, e)
                self._set_lever(inst_id, lever=orig, pos_side="short")
                return False
        self.state.funding_hedges[inst_id] = {
            "sz": float(sz),
            "settle_ts": float(settle_ts),
            "orig_lever": orig,
            "boosted_lever": boosted,
            "opened_ts": time.time(),
            "rate": rate,
        }
        log.info(
            "funding hedge LONG %s sz=%s rate=%.4f%% settle_in=%.0fs lever=%s",
            inst_id,
            sz,
            rate * 100,
            settle_ts - time.time(),
            boosted,
        )
        return True

    def _funding_hedge_tick(self) -> None:
        """Open/close long hedges around negative funding. Exceeds slot cap on purpose."""
        if not bool(self.cfg.funding_hedge_enabled):
            return
        if self._pos_mode != "long_short_mode" and not self.cfg.dry_run:
            return
        now = time.time()
        lead = float(self.cfg.funding_hedge_lead_sec or 180)
        thr = float(self.cfg.funding_hedge_max_rate)
        shorts: dict[str, float] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if inst:
                shorts[inst] = shorts.get(inst, 0.0) + float(leg.get("sz") or 0)

        for inst in list(self.state.funding_hedges or {}):
            row = self.state.funding_hedges.get(inst) or {}
            settle = float(row.get("settle_ts") or 0)
            short_left = float(shorts.get(inst) or 0)
            if short_left <= 1e-9 or (settle > 0 and now >= settle + 12):
                self._unwind_funding_hedge(
                    inst, reason="no_short" if short_left <= 1e-9 else "settled"
                )

        if not shorts:
            return
        for inst, sz in shorts.items():
            if inst in (self.state.funding_hedges or {}):
                continue
            meta = self._funding_meta(inst)
            if not meta or meta.get("rate") is None:
                continue
            rate = float(meta["rate"])
            settle = float(meta.get("settle_ts") or 0)
            if settle <= 0:
                continue
            remain = settle - now
            # Window: (3s, lead] before settle — allow down to last few seconds
            if remain > lead or remain < 3:
                if 0 < remain <= lead * 2 and rate <= thr:
                    log.info(
                        "funding hedge wait %s rate=%.4f%% remain=%.0fs lead=%.0fs src=%s",
                        inst,
                        rate * 100,
                        remain,
                        lead,
                        meta.get("source"),
                    )
                continue
            if rate > thr:
                log.info(
                    "funding hedge skip %s rate=%.4f%% > thr=%.4f%% remain=%.0fs src=%s",
                    inst,
                    rate * 100,
                    thr * 100,
                    remain,
                    meta.get("source"),
                )
                continue
            log.info(
                "funding hedge trigger %s rate=%.4f%% remain=%.0fs src=%s",
                inst,
                rate * 100,
                remain,
                meta.get("source"),
            )
            self._open_funding_hedge(inst, sz, settle, rate)
        if self.state.funding_hedges:
            self._save_state()

    def _board_level_gates(self, board: dict[str, Any]) -> dict[str, Any]:
        """Board-wide gates that block *all* shorts when failing."""
        rets = board.get("rets") or {}
        vals = list(rets.values())
        n = len(rets)
        disp = (max(vals) - min(vals)) if vals else 0.0
        btc = rets.get("BTC-USDT-SWAP")
        elig_ok = n >= 8
        disp_ok = disp >= float(self.cfg.min_disp)
        btc_ok = True
        if self.cfg.skip_btc_up and btc is not None and btc > 0.01:
            btc_ok = False
        return {
            "elig": {"ok": elig_ok, "value": n, "need": "≥8"},
            "dispersion": {
                "ok": disp_ok,
                "value": disp,
                "need": f"≥{float(self.cfg.min_disp)*100:.0f}%",
            },
            "btc": {
                "ok": btc_ok,
                "value": btc,
                "need": "允许上涨" if not self.cfg.skip_btc_up else "BTC涨幅≤1%",
                "enabled": bool(self.cfg.skip_btc_up),
            },
            "ok": bool(elig_ok and disp_ok and btc_ok),
        }

    def _leg_gate_report(
        self,
        board: dict[str, Any],
        inst: str,
        *,
        rank: int,
        funding_cache: dict[str, Optional[float]] | None = None,
    ) -> dict[str, Any]:
        """Per-leg short candidate gates (same rules as ``_pick_shorts``)."""
        rets = board.get("rets") or {}
        vols = board.get("vols") or {}
        px = board.get("px") or {}
        rr = rets.get(inst)
        checks: dict[str, Any] = {}
        need = max(1, int(self.cfg.top_n))
        walk = bool(self.cfg.walk_down_fill)
        if walk:
            checks["top_pool"] = {
                "ok": True,
                "value": rank + 1,
                "need": "walk-down 全池",
                "label": "池",
            }
        else:
            checks["top_pool"] = {
                "ok": rank < need,
                "value": rank + 1,
                "need": f"原始最差Top{need}",
                "label": "Top",
            }
        deny = self._deny_set()
        in_deny = inst in deny
        checks["deny"] = {
            "ok": not in_deny,
            "value": "黑名单" if in_deny else "通过",
            "need": "不在deny",
            "label": "deny",
        }
        ar = abs(float(rr)) if rr is not None else 0.0
        abs_ok = rr is not None and ar >= float(self.cfg.min_abs_ret) and ar < float(
            self.cfg.max_abs_ret
        )
        checks["abs_ret"] = {
            "ok": abs_ok,
            "value": float(rr) if rr is not None else None,
            "need": f"|r|∈[{self.cfg.min_abs_ret*100:.0f}%,{self.cfg.max_abs_ret*100:.0f}%)",
            "label": "|r|",
        }
        vol = float(vols.get(inst) or 0)
        vol_ok = vol >= float(self.cfg.min_vol)
        checks["vol"] = {
            "ok": vol_ok,
            "value": vol,
            "need": f"≥{float(self.cfg.min_vol)/1e6:.0f}M",
            "label": "vol",
        }
        checks["px"] = {
            "ok": inst in px and float(px.get(inst) or 0) > 0,
            "value": px.get(inst),
            "need": "有价",
            "label": "价",
        }
        if self.cfg.funding_filter_enabled:
            cache = funding_cache if funding_cache is not None else {}
            if inst not in cache:
                cache[inst] = self._funding_rate(inst)
            fr = cache[inst]
            if fr is None:
                fr_ok = False
                fr_note = "资金费未知"
            else:
                fr_ok = fr >= float(self.cfg.funding_min_rate)
                fr_note = f"{fr:.4%}"
            checks["funding"] = {
                "ok": fr_ok,
                "value": fr,
                "need": f"≥{float(self.cfg.funding_min_rate):.2%}",
                "label": "费",
                "note": fr_note,
            }
        else:
            checks["funding"] = {
                "ok": True,
                "value": None,
                "need": "关闭",
                "label": "费",
                "enabled": False,
            }
        fail = [k for k, c in checks.items() if not c.get("ok")]
        return {
            "rank": rank + 1,
            "checks": checks,
            "pass": len(fail) == 0,
            "fail": fail,
        }

    def _pick_shorts(self, board: dict[str, Any]) -> list[tuple[str, float, float]]:
        board_g = self._board_level_gates(board)
        if not board_g["ok"]:
            return []
        rets = board["rets"]
        vols = board["vols"]
        px = board["px"]
        # Rank worst→best. Default: walk down until top_n legs pass gates
        # (deny / abs-ret / vol / funding). walk_down_fill=False → TopN-only,
        # except SL-inst cool skips do not consume a TopN slot (replace next).
        losers = sorted(rets.items(), key=lambda x: x[1])  # most negative first
        need = max(1, int(self.cfg.top_n))
        deny = self._deny_set()
        picked: list[tuple[str, float, float]] = []
        considered = 0  # non-cooled names counted toward TopN when walk_down off
        for inst, rr in losers:
            if len(picked) >= need:
                break
            if self._inst_in_sl_cool(inst):
                log.info("skip %s sl_inst_cool", inst)
                continue
            if not bool(self.cfg.walk_down_fill):
                considered += 1
                if considered > need:
                    break
            if inst in deny:
                log.info("skip %s deny_skip", inst)
                continue
            ar = abs(rr)
            if ar < self.cfg.min_abs_ret or ar >= self.cfg.max_abs_ret:
                continue
            if vols.get(inst, 0) < self.cfg.min_vol:
                continue
            if inst not in px:
                continue
            if self.cfg.funding_filter_enabled:
                fr = self._funding_rate(inst)
                if fr is None:
                    log.info("skip %s funding unavailable", inst)
                    continue
                if fr < float(self.cfg.funding_min_rate):
                    log.info(
                        "skip %s funding=%.6f < min=%.6f",
                        inst,
                        fr,
                        float(self.cfg.funding_min_rate),
                    )
                    continue
            picked.append((inst, px[inst], rr))
        return picked

    def _inst_meta(self, inst_id: str) -> dict[str, Any]:
        if inst_id in self._inst_cache:
            return self._inst_cache[inst_id]
        meta = self.client.get_instrument(inst_id)
        self._inst_cache[inst_id] = meta
        return meta

    def _max_order_sz(self, inst_id: str) -> Optional[float]:
        """Exchange / env cap for one market order (contracts)."""
        meta = self._inst_meta(inst_id)
        caps: list[float] = []
        for key in ("maxMktSz", "maxLmtSz", "maxSz"):
            raw = meta.get(key)
            if raw in (None, "", "0"):
                continue
            try:
                caps.append(float(raw))
            except Exception:
                continue
        for env_key in ("BOARD_MAX_ORDER_SZ", "OKX_MAX_ORDER_SZ"):
            raw = (
                self._env_overrides.get(env_key)
                or os.getenv(env_key)
                or ""
            ).strip()
            if not raw:
                continue
            try:
                caps.append(float(raw))
            except Exception:
                continue
        return min(caps) if caps else None

    def _cap_order_sz(self, inst_id: str, sz: int) -> int:
        meta = self._inst_meta(inst_id)
        min_sz = float(meta.get("minSz") or 1)
        lot_sz = float(meta.get("lotSz") or min_sz or 1)
        out = float(max(int(sz), int(min_sz)))
        cap = self._max_order_sz(inst_id)
        if cap is not None and cap > 0:
            out = min(out, cap)
        if lot_sz > 0:
            out = float(int(out // lot_sz) * lot_sz)
        if out < min_sz:
            return 0
        return int(out) if out >= 1 else int(min_sz)

    def _windows_per_day(self) -> int:
        """Margin divisor: max_slots in anytime mode; else BJ entry hour count."""
        if bool(self.cfg.anytime_board):
            return max(1, int(self.cfg.max_slots))
        return max(1, len({int(h) for h in self.cfg.bj_hours}))

    def _windows_remaining(self, now: Optional[datetime] = None) -> int:
        """How many BJ entry windows are left *today including current hour* (logging)."""
        if bool(self.cfg.anytime_board):
            free = max(0, int(self.cfg.max_slots) - len(self.state.open_legs))
            return max(1, free) if free else 1
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        hours = sorted({int(h) for h in self.cfg.bj_hours})
        left = [h for h in hours if h >= int(dt.hour)]
        return max(1, len(left) if left else 1)

    def _margin_budget(
        self,
        equity: float | None = None,
        *,
        avail: float | None = None,
        now: Optional[datetime] = None,
    ) -> float:
        """Budget for *one slot* (anytime) or *one BJ window* (legacy).

        session_budget = min(equity*0.95 / N, avail*0.90, optional cap)
        N = max_slots when anytime, else len(bj_hours).
        """
        del now  # kept for call-site compat; sizing no longer uses remaining windows
        eq = float(equity) if equity is not None and equity > 0 else 0.0
        if eq <= 0:
            eq = float(getattr(self, "_last_equity", 0.0) or 0.0)
        if eq <= 0:
            eq = float(self.cfg.seed_equity or 0.0)
        n_win = self._windows_per_day()
        budget = max(0.0, eq * 0.95) / float(n_win)
        cap = float(self.cfg.max_margin_usdt or 0.0)
        if cap > 0:
            budget = min(budget, cap)
        if avail is None:
            av = self._avail_usdt()
        else:
            av = float(avail)
        if av >= 0:
            budget = min(budget, av * 0.90)
        return max(0.0, budget)

    def _size(
        self,
        inst_id: str,
        last: float,
        n_legs: int,
        equity: float | None = None,
        *,
        margin_usdt: float | None = None,
        avail: float | None = None,
    ) -> int:
        meta = self._inst_meta(inst_id)
        ct_val = float(meta.get("ctVal") or 1)
        min_sz = float(meta.get("minSz") or 1)
        if margin_usdt is not None and margin_usdt > 0:
            margin = float(margin_usdt)
        else:
            budget = self._margin_budget(equity, avail=avail)
            margin = budget / max(n_legs, 1)
        # Reject rather than floor-up to minSz when margin cannot support it (avoids 51008)
        min_need = (min_sz * last * ct_val) / max(float(self.cfg.lever), 1e-9)
        if margin + 1e-9 < min_need:
            log.info(
                "skip size %s: margin=%.4f < min_need=%.4f (minSz=%s)",
                inst_id,
                margin,
                min_need,
                min_sz,
            )
            return 0
        sz = contracts_per_lot(
            last=last,
            margin_usdt=margin,
            lever=float(self.cfg.lever),
            max_lots=1,
            ct_val=ct_val,
            min_sz=min_sz,
        )
        capped = self._cap_order_sz(inst_id, sz)
        if capped != sz:
            log.info("cap order sz %s %s -> %s", inst_id, sz, capped)
        return capped

    def _round_px(self, inst_id: str, px: float) -> float:
        meta = self._inst_meta(inst_id)
        tick = float(meta.get("tickSz") or 0.0001)
        if tick <= 0:
            return px
        return round(round(px / tick) * tick, 10)

    def _session_key(self, now: Optional[datetime] = None) -> Optional[str]:
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        if dt.hour not in self.cfg.bj_hours:
            return None
        elapsed = dt.minute * 60 + dt.second
        win = int(self.cfg.entry_window_sec)
        if bool(self.cfg.no_entry_window):
            win = max(win, 3600)
        if elapsed > win:
            return None
        return f"{dt.strftime('%Y-%m-%d')}_h{dt.hour:02d}"

    def _mark_session_done(self, session: str) -> None:
        # no_entry_window: never lock the hour — TP/空位后同小时可再开
        if session:
            self.state.last_session_key = session
        if bool(self.cfg.no_entry_window):
            return
        if session and session not in self.state.sessions_done:
            self.state.sessions_done.append(session)

    def _set_lever(
        self,
        inst_id: str,
        *,
        lever: Optional[float] = None,
        pos_side: Optional[str] = None,
    ) -> bool:
        lv = float(self.cfg.lever if lever is None else lever)
        body = {
            "instId": inst_id,
            "lever": str(int(lv) if lv >= 1 else lv),
            "mgnMode": self.cfg.td_mode,
        }
        if self._pos_mode == "long_short_mode":
            body["posSide"] = str(pos_side or "short")
        try:
            self.client.set_leverage(body)
            return True
        except Exception as e:
            log.warning("set_lever %s side=%s lever=%s: %s", inst_id, body.get("posSide"), lv, e)
            return False

    def _lookup_order_by_cl(
        self, inst_id: str, cl_ord_id: str
    ) -> Optional[dict[str, Any]]:
        try:
            resp = self.client.get_order(inst_id, cl_ord_id=cl_ord_id)
            row = (resp.get("data") or [None])[0]
            return row if isinstance(row, dict) and row else None
        except Exception as e:
            log.info("order lookup by clOrdId %s %s: %s", inst_id, cl_ord_id, e)
            return None

    def _leg_from_order_row(
        self,
        inst_id: str,
        cid: str,
        row: dict[str, Any],
        *,
        board_last: float,
        session_key: str,
        fallback_sz: int,
    ) -> Optional[LegState]:
        """Build leg from exchange order row (post-timeout recovery)."""
        state = str(row.get("state") or "").lower()
        if state not in {"filled", "partially_filled", "live"}:
            return None
        entry_px = float(board_last)
        for key in ("avgPx", "fillPx", "px"):
            raw_px = row.get(key)
            if raw_px in (None, "", "0"):
                continue
            try:
                got = float(raw_px)
                if got > 0:
                    entry_px = got
                    break
            except Exception:
                continue
        fill_sz = float(fallback_sz)
        for key in ("accFillSz", "fillSz", "sz"):
            raw = row.get(key)
            if raw in (None, "", "0"):
                continue
            try:
                got = float(raw)
                if got > 0:
                    fill_sz = got
                    break
            except Exception:
                continue
        if fill_sz <= 0:
            return None
        # live with zero fill → still pending; wait for fill sync
        if state == "live" and float(row.get("accFillSz") or 0) <= 0:
            log.warning(
                "place ambiguous %s cid=%s still live unfilled — treat as open pending",
                inst_id,
                cid,
            )
            # Keep a placeholder so foreign-flatten won't wipe mid-fill
            fill_sz = float(fallback_sz)
        sl_px = self._round_px(inst_id, entry_px * (1.0 + float(self.cfg.sl_pct)))
        tp_px = self._tp_px(entry_px, inst_id) or 0.0
        sz_i = int(fill_sz) if fill_sz >= 1 else int(max(1, fallback_sz))
        log.warning(
            "recovered SHORT from clOrdId %s sz=%s entry=%s state=%s",
            inst_id,
            sz_i,
            entry_px,
            state,
        )
        return LegState(
            inst_id, cid, float(entry_px), sl_px, sz_i, time.time(), session_key, tp=tp_px
        )

    def _tp_px(self, entry: float, inst_id: str) -> Optional[float]:
        tp = float(self.cfg.tp_pct or 0.0)
        if tp <= 0 or entry <= 0:
            return None
        return self._round_px(inst_id, entry * (1.0 - tp))

    def _attach_protect(self, entry: float, inst_id: str) -> list[dict[str, str]]:
        """Attach exchange SL (+ TP when configured) for a short."""
        sl_px = self._round_px(inst_id, entry * (1.0 + float(self.cfg.sl_pct)))
        algo: dict[str, str] = {
            "slTriggerPx": str(sl_px),
            "slOrdPx": "-1",  # market
            "slTriggerPxType": "last",
        }
        tp_px = self._tp_px(entry, inst_id)
        if tp_px is not None:
            algo["tpTriggerPx"] = str(tp_px)
            algo["tpOrdPx"] = "-1"
            algo["tpTriggerPxType"] = "last"
        return [algo]

    def _protective_algo_body(
        self, inst_id: str, entry: float, sz: float, *, sl_px: float, tp_px: Optional[float]
    ) -> dict[str, Any]:
        use_oco = tp_px is not None and float(tp_px) > 0
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.cfg.td_mode,
            "side": "buy",
            "ordType": "oco" if use_oco else "conditional",
            "sz": str(int(sz) if float(sz) >= 1 else sz),
            "reduceOnly": True,
            "slTriggerPx": str(sl_px),
            "slOrdPx": "-1",
            "slTriggerPxType": "last",
        }
        if use_oco:
            body["tpTriggerPx"] = str(tp_px)
            body["tpOrdPx"] = "-1"
            body["tpTriggerPxType"] = "last"
        if self._pos_mode == "long_short_mode":
            body["posSide"] = "short"
        return body

    def _place_short(self, inst_id: str, last: float, sz: int, session_key: str) -> Optional[LegState]:
        if not self.cfg.dry_run and not self._set_lever(inst_id):
            log.error("skip place %s: set_lever failed", inst_id)
            self.state.last_error = f"set_lever failed {inst_id}"
            return None
        entry_px = float(last)
        sl_px = self._round_px(inst_id, entry_px * (1.0 + float(self.cfg.sl_pct)))
        tp_px = self._tp_px(entry_px, inst_id) or 0.0
        cid = self._new_cl_ord_id(
            f"{session_key.replace('-', '').replace('_', '')}{inst_id.split('-')[0][:4]}"
        )
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.cfg.td_mode,
            "side": "sell",
            "ordType": "market",
            "sz": str(sz),
            "clOrdId": cid,
            "attachAlgoOrds": self._attach_protect(entry_px, inst_id),
        }
        if self._pos_mode == "long_short_mode":
            body["posSide"] = "short"
        if self.cfg.dry_run:
            log.info(
                "[dry] SHORT %s sz=%s last=%s sl=%s tp=%s",
                inst_id,
                sz,
                entry_px,
                sl_px,
                tp_px or "-",
            )
            return LegState(
                inst_id, cid, entry_px, sl_px, sz, time.time(), session_key, tp=tp_px
            )
        try:
            resp = self.client.place_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                msg = row.get("sMsg") or row
                # Duplicate clOrdId often means prior attempt already accepted
                msg_l = str(msg).lower()
                if "clordid" in msg_l or sc in {"51000", "50011", "51400"}:
                    recovered = self._lookup_order_by_cl(inst_id, cid)
                    if recovered:
                        leg = self._leg_from_order_row(
                            inst_id,
                            cid,
                            recovered,
                            board_last=float(last),
                            session_key=session_key,
                            fallback_sz=sz,
                        )
                        if leg:
                            try:
                                self._reattach_sl_remaining(inst_id)
                            except Exception:
                                pass
                            return leg
                log.error("place %s sCode=%s %s", inst_id, sc, msg)
                self.state.last_error = f"sCode={sc} {msg}"[:200]
                return None
            # Attached SL may fail independently of parent order
            attach_ok = True
            for a in row.get("attachAlgoOrds") or []:
                asc = str(a.get("sCode") or "0")
                if asc != "0":
                    attach_ok = False
                    log.warning(
                        "attach TP/SL fail %s sCode=%s %s — place protective algo",
                        inst_id,
                        asc,
                        a.get("sMsg") or a,
                    )
                    break
            fill_sz = sz
            try:
                raw_sz = row.get("accFillSz") or row.get("sz")
                if raw_sz not in (None, "", "0"):
                    got = float(raw_sz)
                    if got > 0:
                        fill_sz = int(got) if got >= 1 else sz
            except Exception:
                fill_sz = sz
            # Prefer avg fill px for entry/SL (slippage)
            for key in ("avgPx", "fillPx", "px"):
                raw_px = row.get(key)
                if raw_px in (None, "", "0"):
                    continue
                try:
                    got_px = float(raw_px)
                    if got_px > 0:
                        entry_px = got_px
                        break
                except Exception:
                    continue
            ord_id = str(row.get("ordId") or "")
            if ord_id and abs(entry_px - float(last)) < 1e-12:
                try:
                    oresp = self.client.get_order(inst_id, ord_id=ord_id)
                    orow = (oresp.get("data") or [{}])[0]
                    for key in ("avgPx", "fillPx", "px"):
                        raw_px = orow.get(key)
                        if raw_px in (None, "", "0"):
                            continue
                        got_px = float(raw_px)
                        if got_px > 0:
                            entry_px = got_px
                            break
                    raw_fill = orow.get("accFillSz")
                    if raw_fill not in (None, "", "0"):
                        got = float(raw_fill)
                        if got > 0:
                            fill_sz = int(got) if got >= 1 else fill_sz
                except Exception as e:
                    log.info("order fill lookup %s: %s", inst_id, e)
            sl_px = self._round_px(inst_id, entry_px * (1.0 + float(self.cfg.sl_pct)))
            tp_px = self._tp_px(entry_px, inst_id) or 0.0
            slip = abs(entry_px - float(last)) / max(float(last), 1e-12)
            if attach_ok and slip > 0.001:
                # Attached protect used board last; re-arm at fill px
                log.info(
                    "fill slip %s last=%.6f fill=%.6f (%.2f%%) — reattach TP/SL@sl=%s tp=%s",
                    inst_id,
                    last,
                    entry_px,
                    slip * 100,
                    sl_px,
                    tp_px or "-",
                )
                try:
                    self._cancel_short_algos(inst_id)
                except Exception:
                    pass
                attach_ok = False
            if not attach_ok:
                try:
                    body_sl = self._protective_algo_body(
                        inst_id,
                        entry_px,
                        float(fill_sz),
                        sl_px=sl_px,
                        tp_px=tp_px if tp_px > 0 else None,
                    )
                    resp_sl = self.client.place_algo_order(body_sl)
                    row_sl = (resp_sl.get("data") or [{}])[0]
                    sc_sl = str(row_sl.get("sCode") or "0")
                    if sc_sl != "0":
                        log.warning(
                            "protective TP/SL %s sCode=%s %s",
                            inst_id,
                            sc_sl,
                            row_sl.get("sMsg") or row_sl,
                        )
                    else:
                        log.info(
                            "protective TP/SL %s sz=%s sl=%s tp=%s",
                            inst_id,
                            fill_sz,
                            sl_px,
                            tp_px or "-",
                        )
                except Exception as e:
                    log.warning("protective TP/SL after attach fail %s: %s", inst_id, e)
            log.info(
                "SHORT %s sz=%s entry=%s (board=%s) sl=%s tp=%s cid=%s",
                inst_id,
                fill_sz,
                entry_px,
                last,
                sl_px,
                tp_px or "-",
                cid,
            )
            return LegState(
                inst_id,
                cid,
                float(entry_px),
                sl_px,
                int(fill_sz),
                time.time(),
                session_key,
                tp=tp_px,
            )
        except Exception as e:
            log.error("place %s: %s — reconcile by clOrdId", inst_id, e)
            self.state.last_error = str(e)[:200]
            recovered = self._lookup_order_by_cl(inst_id, cid)
            if recovered:
                leg = self._leg_from_order_row(
                    inst_id,
                    cid,
                    recovered,
                    board_last=float(last),
                    session_key=session_key,
                    fallback_sz=sz,
                )
                if leg:
                    try:
                        self._reattach_sl_remaining(inst_id)
                    except Exception:
                        pass
                    return leg
            # Position may exist without order visible yet — grace via pending check next tick
            if self._short_position_sz(inst_id) > 0 or self._has_strategy_pending_order(inst_id):
                log.warning(
                    "place ambiguous %s: exchange exposure/pending — keep placeholder leg",
                    inst_id,
                )
                sl_px = self._round_px(inst_id, float(last) * (1.0 + float(self.cfg.sl_pct)))
                tp_px = self._tp_px(float(last), inst_id) or 0.0
                return LegState(
                    inst_id,
                    cid,
                    float(last),
                    sl_px,
                    int(sz),
                    time.time(),
                    session_key,
                    tp=tp_px,
                )
            return None

    def _inst_local_legs(self, inst_id: str) -> list[dict[str, Any]]:
        return [x for x in self.state.open_legs if str(x.get("inst_id")) == inst_id]

    def _cancel_short_algos(self, inst_id: str) -> int:
        """Cancel pending conditional/OCO algos on inst (short SL left after sized reduce)."""
        if self.cfg.dry_run:
            return 0
        n = 0
        for ord_type in ("conditional", "oco", "trigger"):
            try:
                rows = (
                    self.client.get_orders_algo_pending(
                        inst_id=inst_id, ord_type=ord_type
                    ).get("data")
                    or []
                )
            except Exception as e:
                log.warning("algo-pending %s %s: %s", inst_id, ord_type, e)
                continue
            for a in rows:
                ps = str(a.get("posSide") or "").lower()
                if ps and ps not in {"short", "net", ""}:
                    continue
                aid = a.get("algoId")
                if not aid:
                    continue
                try:
                    self.client.cancel_algo_order(inst_id, algo_id=str(aid))
                    n += 1
                except Exception as e:
                    log.warning("cancel-algo %s %s: %s", inst_id, aid, e)
        if n:
            log.info("canceled %s short algos on %s", n, inst_id)
        return n

    def _short_sl_algo_cover_sz(self, inst_id: str) -> float:
        """Sum of pending short protect algo sizes. -1 = lookup failed; 0 = none.

        When tp_pct>0, only OCO/algos that include *both* TP and SL count as cover.
        """
        if self.cfg.dry_run:
            return 1e18
        need_tp = float(self.cfg.tp_pct or 0.0) > 0
        looked = False
        any_fail = False
        total = 0.0
        found = False
        for ord_type in ("conditional", "oco", "trigger"):
            try:
                rows = (
                    self.client.get_orders_algo_pending(
                        inst_id=inst_id, ord_type=ord_type
                    ).get("data")
                    or []
                )
                looked = True
            except Exception as e:
                any_fail = True
                log.warning("algo-pending cover %s %s: %s", inst_id, ord_type, e)
                continue
            for a in rows:
                ps = str(a.get("posSide") or "").lower()
                if ps and ps not in {"short", "net", ""}:
                    continue
                sl_px = a.get("slTriggerPx")
                if sl_px in (None, "", "0"):
                    continue
                if need_tp:
                    tp_px = a.get("tpTriggerPx")
                    if tp_px in (None, "", "0"):
                        continue
                found = True
                try:
                    total += abs(float(a.get("sz") or a.get("actualSz") or 0))
                except Exception:
                    pass
        # Partial endpoint failure → unknown (do not treat as cover=0 and cancel)
        if any_fail or not looked:
            return -1.0
        if not found:
            return 0.0
        # Found SL(s) but sz fields empty → treat as unknown coverage
        if total <= 0:
            return -1.0
        return total

    def _emergency_flatten_inst(self, inst_id: str) -> bool:
        """Force-flat ALL short size on inst. True only if exchange short is ~0."""
        if self.cfg.dry_run:
            return True
        try:
            self._cancel_short_algos(inst_id)
        except Exception:
            pass
        exch = self._short_position_sz(inst_id)
        if exch < 0:
            log.warning("emergency flatten %s: pos lookup failed", inst_id)
            return False
        if exch <= 1e-9:
            return True
        # Bypass sibling sized-reduce: wipe entire instrument short
        try:
            kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
            if self._pos_mode == "long_short_mode":
                kwargs["pos_side"] = "short"
            self.client.close_position(inst_id, **kwargs)
        except Exception as e:
            log.warning("emergency close_position %s: %s — market reduce all", inst_id, e)
            try:
                body: dict[str, Any] = {
                    "instId": inst_id,
                    "tdMode": self.cfg.td_mode,
                    "side": "buy",
                    "ordType": "market",
                    "sz": str(int(exch) if exch >= 1 else exch),
                    "reduceOnly": True,
                    "clOrdId": self._new_cl_ord_id("ef"),
                }
                if self._pos_mode == "long_short_mode":
                    body["posSide"] = "short"
                resp = self.client.place_order(body)
                row = (resp.get("data") or [{}])[0]
                if str(row.get("sCode") or "0") != "0":
                    log.error(
                        "emergency reduce %s sCode=%s %s",
                        inst_id,
                        row.get("sCode"),
                        row.get("sMsg") or row,
                    )
                    return False
            except Exception as e2:
                log.error("emergency reduce %s: %s", inst_id, e2)
                return False
        left = self._short_position_sz(inst_id)
        if left < 0:
            log.warning("emergency flatten %s: post lookup failed", inst_id)
            return False
        if left > 1e-9:
            log.error("emergency flatten %s still left=%.4f", inst_id, left)
            return False
        log.warning("emergency flatten OK %s", inst_id)
        return True

    def _ensure_open_legs_have_sl(self) -> None:
        """Re-hang SL if missing or algo sz cannot cover exchange short size."""
        if self.cfg.dry_run or not self.state.open_legs:
            return
        seen: set[str] = set()
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            if not inst or inst in seen:
                continue
            seen.add(inst)
            exch = self._short_position_sz(inst)
            if exch < 0:
                continue
            if exch <= 0:
                continue
            cover = self._short_sl_algo_cover_sz(inst)
            if cover < 0:
                # Unknown coverage: never cancel existing protection
                log.warning(
                    "open short %s: algo cover lookup failed — keep existing SL",
                    inst,
                )
                continue
            if cover + 1e-6 >= exch:
                continue
            log.warning(
                "open short %s TP/SL cover=%.4f < exch=%.4f — cancel+reattach",
                inst,
                cover,
                exch,
            )
            self._cancel_short_algos(inst)
            self._reattach_sl_remaining(inst)
            new_cover = self._short_sl_algo_cover_sz(inst)
            if new_cover >= 0 and new_cover + 1e-6 >= exch:
                continue
            log.error(
                "SL reattach incomplete %s cover=%s exch=%.4f — emergency flatten",
                inst,
                new_cover,
                exch,
            )
            sk_before = {
                str(x.get("session_key") or "")
                for x in self.state.open_legs
                if str(x.get("inst_id") or "") == inst and str(x.get("session_key") or "")
            }
            ok = self._emergency_flatten_inst(inst)
            if not ok:
                log.error(
                    "emergency flatten failed %s — KEEP local legs (do not orphan)",
                    inst,
                )
                try:
                    self._reattach_sl_remaining(inst)
                except Exception:
                    pass
                continue
            self.state.open_legs = [
                x for x in self.state.open_legs if str(x.get("inst_id") or "") != inst
            ]
            for sk in sk_before:
                if sk and not any(
                    str(x.get("session_key") or "") == sk for x in self.state.open_legs
                ):
                    self._mark_session_done(sk)

    def _reattach_sl_remaining(self, inst_id: str) -> None:
        """After sized flatten (or failed reduce), put TP+SL back on leftover short size."""
        if self.cfg.dry_run:
            return
        rem = self._inst_local_legs(inst_id)
        if not rem:
            return
        exch = self._short_position_sz(inst_id)
        if exch < 0:
            # Lookup failed — still try using local leg sizes so we don't leave naked short
            exch = sum(float(x.get("sz") or 0) for x in rem)
            log.warning(
                "reattach TP/SL %s: pos lookup failed, fallback local_sz=%.4f",
                inst_id,
                exch,
            )
        if exch <= 0:
            return
        # Short SL: tightest remaining stop (lowest trigger above market)
        sls = [float(x.get("sl") or 0) for x in rem if float(x.get("sl") or 0) > 0]
        sl_px = min(sls) if sls else 0.0
        entry = float(rem[-1].get("entry") or 0)
        if sl_px <= 0 and entry > 0:
            sl_px = self._round_px(inst_id, entry * (1.0 + float(self.cfg.sl_pct)))
        if sl_px <= 0:
            return
        # Short TP: tightest remaining (highest trigger below entry)
        tps = [float(x.get("tp") or 0) for x in rem if float(x.get("tp") or 0) > 0]
        tp_px: Optional[float] = max(tps) if tps else None
        if tp_px is None and entry > 0:
            tp_px = self._tp_px(entry, inst_id)
        body = self._protective_algo_body(
            inst_id, entry, exch, sl_px=sl_px, tp_px=tp_px
        )
        try:
            resp = self.client.place_algo_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                log.warning(
                    "reattach TP/SL %s sCode=%s %s", inst_id, sc, row.get("sMsg") or row
                )
                return
            log.info(
                "reattach TP/SL %s sz=%s sl=%s tp=%s",
                inst_id,
                exch,
                sl_px,
                tp_px or "-",
            )
        except Exception as e:
            log.warning("reattach TP/SL %s: %s", inst_id, e)

    def _close_inst(self, inst_id: str, sz: Optional[float] = None) -> bool:
        """Close short exposure.

        Prefer size-reduce when ``sz`` is set — H00/H01 often share the same
        inst; OKX ``close-position`` would wipe *both* hours' size.
        Never call close-position while other local legs share inst.
        If algos were canceled and reduce fails, reattach SL before returning.
        Position lookup failure (-1) is NOT treated as flat.
        """
        if self.cfg.dry_run:
            log.info("[dry] close %s sz=%s", inst_id, sz)
            return True

        siblings = len(self._inst_local_legs(inst_id))
        has_sibling = siblings > 1
        canceled = False

        def _ensure_cancel() -> None:
            nonlocal canceled
            if not canceled:
                self._cancel_short_algos(inst_id)
                canceled = True

        def _restore_sl_if_needed() -> None:
            # Restore for ANY canceled path that failed (sole or sibling)
            if not canceled:
                return
            try:
                self._reattach_sl_remaining(inst_id)
            except Exception as e:
                log.error("restore SL after failed close %s: %s", inst_id, e)

        def _reduce(use_sz: float) -> bool:
            body: dict[str, Any] = {
                "instId": inst_id,
                "tdMode": self.cfg.td_mode,
                "side": "buy",
                "ordType": "market",
                "sz": str(int(use_sz) if float(use_sz) >= 1 else use_sz),
                "reduceOnly": True,
                "clOrdId": self._new_cl_ord_id("rd"),
            }
            if self._pos_mode == "long_short_mode":
                body["posSide"] = "short"
            resp = self.client.place_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                raise RuntimeError(f"sCode={sc} {row.get('sMsg') or row}")
            log.info("reduce SHORT %s sz=%s", inst_id, use_sz)
            return True

        def _pos_sz() -> float:
            """Exchange short size; -1 = lookup failed (do not treat as flat)."""
            return self._short_position_sz(inst_id)

        want = float(sz) if sz is not None and float(sz) > 0 else 0.0

        # Sibling hours share inst → sized reduce only; never close-position
        if has_sibling:
            if want <= 0:
                exch = _pos_sz()
                if exch < 0:
                    log.warning("sibling close %s: pos lookup failed — abort", inst_id)
                    return False
                if exch == 0:
                    return True
                want = exch / float(siblings)
                log.warning(
                    "sibling close %s missing sz — infer %.4f (=exch/%s)",
                    inst_id,
                    want,
                    siblings,
                )
            if want <= 0:
                log.error("refuse close %s — sibling legs, no usable sz", inst_id)
                return False
            try:
                _ensure_cancel()
                _reduce(want)
                return True
            except Exception as e:
                log.warning("sized close %s sz=%s: %s — retry clipped", inst_id, want, e)
                try:
                    close_sz = _pos_sz()
                    if close_sz < 0:
                        log.warning(
                            "sized close retry %s: pos lookup failed — restore SL",
                            inst_id,
                        )
                        _restore_sl_if_needed()
                        return False
                    if close_sz == 0:
                        return True
                    use_sz = min(want, close_sz)
                    if use_sz <= 0:
                        _restore_sl_if_needed()
                        return False
                    _ensure_cancel()
                    _reduce(use_sz)
                    return True
                except Exception as e2:
                    log.error("sized close retry %s: %s", inst_id, e2)
                    _restore_sl_if_needed()
                    return False

        # Sole local leg — sized reduce when want>0 must NOT fall through to
        # close_position (excess cleanup leaves strategy size on purpose).
        if want > 0:
            try:
                _ensure_cancel()
                _reduce(want)
                left = _pos_sz()
                if left < 0:
                    log.warning(
                        "sole reduce %s: pos lookup failed after cancel — restore SL, abort",
                        inst_id,
                    )
                    _restore_sl_if_needed()
                    return False
                # Success even if residual remains (caller may reattach SL)
                return True
            except Exception as e:
                log.warning("sized close %s sz=%s: %s — retry clipped", inst_id, want, e)
                try:
                    close_sz = _pos_sz()
                    if close_sz < 0:
                        log.warning(
                            "sized close retry %s: pos lookup failed — restore SL",
                            inst_id,
                        )
                        _restore_sl_if_needed()
                        return False
                    if close_sz == 0:
                        return True
                    use_sz = min(want, close_sz)
                    if use_sz <= 0:
                        _restore_sl_if_needed()
                        return False
                    _ensure_cancel()
                    _reduce(use_sz)
                    return True
                except Exception as e2:
                    log.error("sized close retry %s: %s", inst_id, e2)
                    _restore_sl_if_needed()
                    return False

        # Full close only when sz was not specified (orphan / wipe)
        try:
            kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
            if self._pos_mode == "long_short_mode":
                kwargs["pos_side"] = "short"
            self.client.close_position(inst_id, **kwargs)
            left_c = _pos_sz()
            if left_c < 0:
                log.warning(
                    "close_position %s: ok but pos lookup failed — restore SL, abort",
                    inst_id,
                )
                _restore_sl_if_needed()
                return False
            if left_c > 1e-9:
                log.warning(
                    "close_position %s still left=%.4f — try market reduce",
                    inst_id,
                    left_c,
                )
                try:
                    _ensure_cancel()
                    _reduce(left_c)
                    left_c2 = _pos_sz()
                    if left_c2 < 0 or left_c2 > 1e-9:
                        _restore_sl_if_needed()
                        return False
                except Exception as e3:
                    log.error("post close_position reduce %s: %s", inst_id, e3)
                    _restore_sl_if_needed()
                    return False
            return True
        except Exception as e:
            log.warning("close_position %s: %s — try market buy", inst_id, e)
            try:
                close_sz = _pos_sz()
                if close_sz < 0:
                    log.warning("force close %s: pos lookup failed — restore SL", inst_id)
                    _restore_sl_if_needed()
                    return False
                if close_sz == 0:
                    return True
                use_sz = min(want, close_sz) if want > 0 else close_sz
                _ensure_cancel()
                _reduce(use_sz)
                left2 = _pos_sz()
                if left2 < 0:
                    log.warning(
                        "force reduce %s: pos lookup failed — restore SL",
                        inst_id,
                    )
                    _restore_sl_if_needed()
                    return False
                if left2 > 1e-9:
                    log.warning("force reduce %s still left=%.4f — restore SL", inst_id, left2)
                    _restore_sl_if_needed()
                    return False
                return True
            except Exception as e2:
                log.error("force close %s: %s", inst_id, e2)
                _restore_sl_if_needed()
                return False

    @staticmethod
    def _hour_suffix(session_key: str) -> str:
        """'2026-08-09_h00' → '_h00'."""
        sk = str(session_key or "")
        i = sk.rfind("_h")
        return sk[i:] if i >= 0 else ""

    def _past5_sl_rate(self) -> Optional[float]:
        hist = list(self.state.session_sl_history or [])
        if len(hist) < 5:
            return None
        xs = [float(x.get("sl_frac") or 0.0) for x in hist[-5:]]
        return sum(xs) / 5.0

    def _cool_blocked(self) -> tuple[bool, Optional[float]]:
        if not bool(self.cfg.cool_enabled):
            return False, self._past5_sl_rate()
        rate = self._past5_sl_rate()
        if rate is None:
            return False, None
        return rate >= float(self.cfg.cool_past5_sl), rate

    def _prune_sl_inst_cool(self, now: Optional[float] = None) -> None:
        now_ts = float(now if now is not None else time.time())
        cur = dict(self.state.sl_inst_cool_until or {})
        if not cur:
            return
        kept = {k: float(v) for k, v in cur.items() if float(v) > now_ts}
        if len(kept) != len(cur):
            self.state.sl_inst_cool_until = kept

    def _mark_sl_inst_cool(self, inst_id: str, *, now: Optional[float] = None) -> None:
        if not bool(self.cfg.sl_inst_cool_enabled):
            return
        sec = float(self.cfg.sl_inst_cool_sec or 0)
        if sec <= 0:
            return
        inst = str(inst_id or "")
        if not inst:
            return
        now_ts = float(now if now is not None else time.time())
        until = now_ts + sec
        prev = float((self.state.sl_inst_cool_until or {}).get(inst) or 0)
        self.state.sl_inst_cool_until[inst] = max(prev, until)
        log.info(
            "SL inst cool %s until=%.0f (%.0fs)",
            inst,
            until,
            sec,
        )

    def _inst_in_sl_cool(self, inst_id: str, *, now: Optional[float] = None) -> bool:
        if not bool(self.cfg.sl_inst_cool_enabled):
            return False
        self._prune_sl_inst_cool(now)
        until = float((self.state.sl_inst_cool_until or {}).get(str(inst_id) or "") or 0)
        if until <= 0:
            return False
        now_ts = float(now if now is not None else time.time())
        return until > now_ts

    def _note_closed_leg_sl(self, inst_id: str, hit_sl: bool) -> None:
        if hit_sl:
            self._mark_sl_inst_cool(inst_id)

    def _short_position_sz(self, inst_id: str) -> float:
        """Short size on exchange for this inst (0 if flat). -1 if lookup failed.

        Classify by ``posSide`` first so a transient wrong ``_pos_mode`` cannot
        treat hedge shorts (pos>0, posSide=short) as flat.
        """
        try:
            pos = self.client.get_positions(inst_id)
        except Exception:
            return -1.0
        total = 0.0
        for p in pos.get("data") or []:
            if str(p.get("instId") or "") != inst_id:
                continue
            raw = float(p.get("pos") or 0)
            if abs(raw) < 1e-12:
                continue
            ps = str(p.get("posSide") or "").lower()
            if ps == "short":
                total += abs(raw)
            elif ps == "long":
                continue
            elif raw < 0:
                # net / unsigned: short is negative
                total += abs(raw)
        return total

    @staticmethod
    def _leg_path_hit_sl(
        inst_id: str,
        entry: float,
        sl_px: float,
        opened_ts: float,
        *,
        refresh_tip: bool = False,
    ) -> bool:
        """Did short hit price SL since open (1H high >= sl_px)?"""
        if entry <= 0 or sl_px <= 0:
            return False
        try:
            rows = ensure_candles(
                inst_id, "1H", limit=48, refresh_tip=bool(refresh_tip)
            )
        except Exception:
            return False
        since_ms = int(float(opened_ts) // 3600 * 3600 * 1000)  # entry hour bucket, not prior hour
        for row in rows:
            try:
                ts = int(row[0])
                hi = float(row[2])
            except Exception:
                continue
            if ts < since_ms:
                continue
            if hi >= sl_px:
                return True
        return False

    def _leg_fill_sl_verdict(
        self,
        inst_id: str,
        sl_px: float,
        opened_ts: float,
    ) -> Optional[bool]:
        """SL from fills since open.

        Returns:
          True  — buy-to-close fill reached ~SL
          False — had buy-to-close fill(s) but none near SL (TP / manual below SL)
          None  — no usable fill evidence (API fail or no closes yet)
        """
        if sl_px <= 0 or opened_ts <= 0:
            return None
        try:
            resp = self.client.get_fills(inst_type="SWAP", inst_id=inst_id, limit=50)
        except Exception as e:
            log.warning("fills for SL detect %s: %s", inst_id, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        thresh = float(sl_px) * 0.995
        saw_close = False
        for f in resp.get("data") or []:
            try:
                if str(f.get("instId") or "") != inst_id:
                    continue
                if str(f.get("side") or "").lower() != "buy":
                    continue
                t = int(f.get("fillTime") or f.get("ts") or 0)
                if t < opened_ms:
                    continue
                saw_close = True
                px = float(f.get("fillPx") or 0)
                if px >= thresh:
                    return True
            except Exception:
                continue
        if saw_close:
            return False
        return None

    def _leg_fill_hit_sl(
        self,
        inst_id: str,
        sl_px: float,
        opened_ts: float,
    ) -> bool:
        """True if a buy-to-close fill since open reached ~SL (exchange OCO)."""
        return self._leg_fill_sl_verdict(inst_id, sl_px, opened_ts) is True

    def _leg_closed_hit_sl(self, leg: dict[str, Any]) -> bool:
        """True if SL was hit. Prefer fills; 1H path only when fills inconclusive."""
        inst = str(leg.get("inst_id") or "")
        entry = float(leg.get("entry") or 0)
        sl_px = float(leg.get("sl") or 0)
        if sl_px <= 0 and entry > 0:
            sl_px = entry * (1.0 + float(self.cfg.sl_pct))
        opened_ts = float(leg.get("opened_ts") or 0)
        # Fills first: a TP close must not cool just because the entry-hour high
        # also touched SL earlier (1H bucket includes pre-entry path).
        verdict = self._leg_fill_sl_verdict(inst, sl_px, opened_ts)
        if verdict is not None:
            return bool(verdict)
        if self._leg_path_hit_sl(inst, entry, sl_px, opened_ts, refresh_tip=False):
            return True
        if self._leg_path_hit_sl(inst, entry, sl_px, opened_ts, refresh_tip=True):
            return True
        return False

    def _track_register(self, session: str, legs: list[dict[str, Any]], *, shadow: bool) -> None:
        """Register or merge session track. Merge preserves done/n_sl across partial fills."""
        if not session or not legs:
            return
        prev = self.state.session_track.get(session)
        if (
            prev
            and bool(prev.get("shadow")) == bool(shadow)
            and not bool(shadow)
        ):
            by_inst: dict[str, dict[str, Any]] = {
                str(l.get("inst_id")): dict(l) for l in (prev.get("legs") or [])
            }
            for x in legs:
                inst = str(x.get("inst_id") or "")
                if not inst:
                    continue
                if inst in by_inst:
                    if not by_inst[inst].get("done"):
                        by_inst[inst]["entry"] = float(x.get("entry") or 0)
                        by_inst[inst]["sl"] = float(x.get("sl") or 0)
                else:
                    by_inst[inst] = {
                        "inst_id": inst,
                        "entry": float(x.get("entry") or 0),
                        "sl": float(x.get("sl") or 0),
                        "done": False,
                    }
            legs_out = list(by_inst.values())
            n_done = sum(1 for l in legs_out if l.get("done"))
            # Keep prior n_sl; never reset on merge
            self.state.session_track[session] = {
                "session": session,
                "shadow": False,
                "n_legs": len(legs_out),
                "n_sl": int(prev.get("n_sl") or 0),
                "n_done": n_done,
                "opened_ts": float(prev.get("opened_ts") or time.time()),
                "legs": legs_out,
            }
            return
        self.state.session_track[session] = {
            "session": session,
            "shadow": bool(shadow),
            "n_legs": len(legs),
            "n_sl": 0,
            "n_done": 0,
            "opened_ts": time.time(),
            "legs": [
                {
                    "inst_id": str(x.get("inst_id")),
                    "entry": float(x.get("entry") or 0),
                    "sl": float(x.get("sl") or 0),
                    "done": False,
                }
                for x in legs
            ],
        }

    def _track_mark(self, session: str, inst_id: str, *, hit_sl: bool) -> None:
        tr = self.state.session_track.get(session)
        if not tr:
            return
        for leg in tr.get("legs") or []:
            if str(leg.get("inst_id")) != inst_id or leg.get("done"):
                continue
            leg["done"] = True
            tr["n_done"] = int(tr.get("n_done") or 0) + 1
            if hit_sl:
                tr["n_sl"] = int(tr.get("n_sl") or 0) + 1
            break
        self._track_finalize(session)

    def _track_finalize(self, session: str) -> None:
        tr = self.state.session_track.get(session)
        if not tr:
            return
        n_legs = int(tr.get("n_legs") or 0)
        n_done = int(tr.get("n_done") or 0)
        if n_legs <= 0 or n_done < n_legs:
            return
        n_sl = int(tr.get("n_sl") or 0)
        sl_frac = n_sl / float(n_legs)
        row = {
            "session": session,
            "n_legs": n_legs,
            "n_sl": n_sl,
            "sl_frac": round(sl_frac, 4),
            "shadow": bool(tr.get("shadow")),
            "ts": time.time(),
        }
        self.state.session_sl_history.append(row)
        self.state.session_sl_history = list(self.state.session_sl_history)[-80:]
        self.state.session_track.pop(session, None)
        log.info(
            "session_outcome %s sl_frac=%.2f (%s/%s) shadow=%s past5=%s",
            session,
            sl_frac,
            n_sl,
            n_legs,
            row["shadow"],
            self._past5_sl_rate(),
        )

    def _leg_in_pos_grace(self, leg: dict[str, Any], *, now_ts: float | None = None) -> bool:
        """True if leg was opened recently (pos API may still show 0)."""
        try:
            opened = float(leg.get("opened_ts") or 0)
        except Exception:
            return False
        if opened <= 0:
            return False
        t = float(now_ts) if now_ts is not None else time.time()
        return (t - opened) < float(_POS_SYNC_GRACE_SEC)

    def _new_cl_ord_id(self, tag: str = "x") -> str:
        """Strategy-tagged clOrdId so foreign-cancel will not touch it."""
        raw = f"{PREFIX}{tag}{int(time.time() * 1000) % 10_000_000}{os.getpid() % 1000}"
        return raw[:32]

    def _sync_open_from_exchange(self) -> None:
        """Reconcile legs with exchange; LIFO per inst when H00/H01 share a coin.

        Manual partial closes usually hit the newest leg first — attribute deficit
        newest→oldest so H01 closes are not booked onto an older H00 leg.
        Full wipe / SL still clears all legs for that inst.

        Strategy legs may be closed manually on the exchange — we drop local legs
        to match and lock that session so we do not re-enter the same window.
        Fresh opens within ``_POS_SYNC_GRACE_SEC`` are kept if pos still shows 0/lag.
        Does NOT adopt excess size (manual adds) — excess is flattened by
        ``_flatten_foreign_positions``.
        """
        from collections import defaultdict

        now_ts = time.time()
        before_sessions = {
            str(leg.get("session_key") or "")
            for leg in self.state.open_legs
            if str(leg.get("session_key") or "")
        }

        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for leg in self.state.open_legs:
            groups[str(leg["inst_id"])].append(leg)

        keep: list[dict[str, Any]] = []
        for inst, legs in groups.items():
            # Newest first: manual reduce → drop H01 before H00 when sizes shrink
            legs.sort(key=lambda x: float(x.get("opened_ts") or 0), reverse=True)
            exch_sz = self._short_position_sz(inst)
            if exch_sz < 0:
                keep.extend(legs)
                continue

            total_leg = sum(float(x.get("sz") or 0) for x in legs)
            if exch_sz + 1e-9 >= total_leg:
                # Keep local sizes; any exchange excess is foreign → flatten later
                keep.extend(legs)
                continue

            # Pos lag after fresh open: keep all legs for this inst
            if any(self._leg_in_pos_grace(leg, now_ts=now_ts) for leg in legs):
                log.warning(
                    "pos sync grace %s exch=%.4f local=%.4f — keep legs (fill lag?)",
                    inst,
                    exch_sz,
                    total_leg,
                )
                keep.extend(legs)
                continue

            if exch_sz <= 0:
                for leg in legs:
                    hit_sl = self._leg_closed_hit_sl(leg)
                    log.info(
                        "strategy leg closed on exchange (manual OK) %s path_sl=%s session=%s",
                        inst,
                        hit_sl,
                        leg.get("session_key"),
                    )
                    self._track_mark(str(leg.get("session_key") or ""), inst, hit_sl=hit_sl)
                    self._note_closed_leg_sl(inst, hit_sl)
                continue

            deficit = total_leg - exch_sz
            min_sz = float(self._inst_meta(inst).get("minSz") or 1)
            for leg in legs:
                leg_sz = float(leg.get("sz") or 0)
                if deficit <= 1e-9:
                    keep.append(leg)
                    continue
                if deficit + 1e-9 >= leg_sz:
                    deficit -= leg_sz
                    hit_sl = self._leg_closed_hit_sl(leg)
                    log.info(
                        "strategy leg reduced on exchange (manual OK) %s path_sl=%s "
                        "session=%s sz=%s",
                        inst,
                        hit_sl,
                        leg.get("session_key"),
                        leg_sz,
                    )
                    self._track_mark(str(leg.get("session_key") or ""), inst, hit_sl=hit_sl)
                    self._note_closed_leg_sl(inst, hit_sl)
                    continue
                new_sz = leg_sz - deficit
                deficit = 0.0
                if new_sz + 1e-9 >= min_sz:
                    log.info(
                        "strategy leg partial reduce on exchange (manual OK) %s "
                        "%.4f -> %.4f session=%s",
                        inst,
                        leg_sz,
                        new_sz,
                        leg.get("session_key"),
                    )
                    leg["sz"] = int(new_sz) if new_sz >= 1 else new_sz
                    keep.append(leg)
                else:
                    hit_sl = self._leg_closed_hit_sl(leg)
                    log.info(
                        "strategy leg dust-closed on exchange (manual OK) %s path_sl=%s "
                        "session=%s",
                        inst,
                        hit_sl,
                        leg.get("session_key"),
                    )
                    self._track_mark(str(leg.get("session_key") or ""), inst, hit_sl=hit_sl)
                    self._note_closed_leg_sl(inst, hit_sl)

        self.state.open_legs = keep

        # Full board closed externally → lock session (avoid same-window re-entry)
        after_sessions = {
            str(leg.get("session_key") or "")
            for leg in self.state.open_legs
            if str(leg.get("session_key") or "")
        }
        for sk in before_sessions:
            if sk and sk not in after_sessions and sk not in self.state.sessions_done:
                log.warning(
                    "session %s fully closed on exchange — lock (no re-entry this window)",
                    sk,
                )
                self._mark_session_done(sk)

    def _swap_exposures(self) -> dict[str, dict[str, float]]:
        """All SWAP exposures: inst -> {long, short}.

        Prefer ``posSide`` (hedge mode). Fall back to signed ``pos`` for net mode.
        Never classify hedge shorts as longs when ``posSide=short`` and pos>0.
        """
        out: dict[str, dict[str, float]] = {}
        try:
            pos = self.client.get_positions(inst_type="SWAP")
        except Exception as e:
            log.warning("list SWAP positions: %s", e)
            return out
        for p in pos.get("data") or []:
            inst = str(p.get("instId") or "")
            if not inst or "-SWAP" not in inst:
                continue
            try:
                raw = float(p.get("pos") or 0)
            except Exception:
                continue
            if abs(raw) < 1e-12:
                continue
            ps = str(p.get("posSide") or "").lower()
            slot = out.setdefault(inst, {"long": 0.0, "short": 0.0})
            if ps == "long":
                slot["long"] += abs(raw)
            elif ps == "short":
                slot["short"] += abs(raw)
            elif ps in {"net", ""}:
                if raw > 0:
                    slot["long"] += raw
                else:
                    slot["short"] += abs(raw)
            else:
                # unknown side tag — use sign
                if raw > 0:
                    slot["long"] += raw
                else:
                    slot["short"] += abs(raw)
        return out

    def _close_long_full(self, inst_id: str) -> bool:
        """Wipe long side (strategy never holds long — treat as manual)."""
        if self.cfg.dry_run:
            log.info("[dry] close LONG %s", inst_id)
            return True
        try:
            kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
            if self._pos_mode == "long_short_mode":
                kwargs["pos_side"] = "long"
            self.client.close_position(inst_id, **kwargs)
            log.warning("flattened foreign LONG %s", inst_id)
            return True
        except Exception as e:
            log.error("close foreign LONG %s: %s — try market sell", inst_id, e)
            try:
                expos = self._swap_exposures().get(inst_id) or {}
                long_sz = float(expos.get("long") or 0)
                if long_sz <= 1e-9:
                    return True
                body: dict[str, Any] = {
                    "instId": inst_id,
                    "tdMode": self.cfg.td_mode,
                    "side": "sell",
                    "ordType": "market",
                    "sz": str(int(long_sz) if long_sz >= 1 else long_sz),
                    "reduceOnly": True,
                    "clOrdId": self._new_cl_ord_id("fl"),
                }
                if self._pos_mode == "long_short_mode":
                    body["posSide"] = "long"
                resp = self.client.place_order(body)
                row = (resp.get("data") or [{}])[0]
                sc = str(row.get("sCode") or "0")
                if sc != "0":
                    raise RuntimeError(f"sCode={sc} {row.get('sMsg') or row}")
                log.warning("flattened foreign LONG %s via market", inst_id)
                return True
            except Exception as e2:
                log.error("close foreign LONG market %s: %s", inst_id, e2)
                return False

    def _has_strategy_pending_order(self, inst_id: str) -> bool:
        """True if a live SWAP order for inst still carries strategy clOrdId prefix."""
        try:
            resp = self.client.get_orders_pending(inst_type="SWAP", inst_id=inst_id)
        except Exception:
            return False
        for o in resp.get("data") or []:
            if str(o.get("clOrdId") or "").startswith(PREFIX):
                return True
        return False

    def _inst_in_open_grace(self, inst_id: str) -> bool:
        """True if strategy just opened this inst (pos may lag; do not orphan-flatten)."""
        now_ts = time.time()
        for leg in self.state.open_legs:
            if str(leg.get("inst_id") or "") != inst_id:
                continue
            if self._leg_in_pos_grace(leg, now_ts=now_ts):
                return True
        return False

    def _flatten_orphan_short(self, inst_id: str, short_sz: float) -> bool:
        """Wipe short with no local legs. Never reattach SL on failure (manual/orphan)."""
        if self.cfg.dry_run:
            log.info("[dry] flatten orphan SHORT %s sz=%s", inst_id, short_sz)
            return True
        want = float(short_sz)
        if want <= 1e-9:
            return True
        try:
            self._cancel_short_algos(inst_id)
        except Exception:
            pass

        def _market_reduce(use_sz: float) -> None:
            body: dict[str, Any] = {
                "instId": inst_id,
                "tdMode": self.cfg.td_mode,
                "side": "buy",
                "ordType": "market",
                "sz": str(int(use_sz) if float(use_sz) >= 1 else use_sz),
                "reduceOnly": True,
                "clOrdId": self._new_cl_ord_id("fo"),
            }
            if self._pos_mode == "long_short_mode":
                body["posSide"] = "short"
            resp = self.client.place_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                raise RuntimeError(f"sCode={sc} {row.get('sMsg') or row}")

        closed_via = ""
        try:
            kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
            if self._pos_mode == "long_short_mode":
                kwargs["pos_side"] = "short"
            self.client.close_position(inst_id, **kwargs)
            closed_via = "close_position"
        except Exception as e:
            log.warning("orphan close_position %s: %s — market reduce", inst_id, e)
            try:
                _market_reduce(want)
                closed_via = "market"
            except Exception as e2:
                log.error("orphan market reduce %s: %s", inst_id, e2)
                return False

        time.sleep(0.4)
        left = self._short_position_sz(inst_id)
        if left < 0:
            log.warning(
                "orphan SHORT %s via=%s — pos lookup failed; retry next tick",
                inst_id,
                closed_via,
            )
            return False
        if left > 1e-9:
            log.warning(
                "orphan SHORT %s still left=%.4f after %s — market reduce",
                inst_id,
                left,
                closed_via,
            )
            try:
                _market_reduce(left)
            except Exception as e3:
                log.error("orphan leftover reduce %s: %s", inst_id, e3)
                return False
            time.sleep(0.35)
            left2 = self._short_position_sz(inst_id)
            if left2 < 0 or left2 > 1e-9:
                log.error("orphan SHORT %s still open left=%s", inst_id, left2)
                return False
        log.warning("flattened foreign/manual SHORT %s via=%s", inst_id, closed_via)
        return True

    def _flatten_foreign_positions(self) -> None:
        """No manual opens: close longs, orphan shorts, and short size above local legs."""
        if self.cfg.dry_run:
            return
        local_short: dict[str, float] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if not inst:
                continue
            local_short[inst] = local_short.get(inst, 0.0) + float(leg.get("sz") or 0)

        exposures = self._swap_exposures()
        if not exposures and not local_short:
            return
        reattach: set[str] = set()
        for inst, sides in exposures.items():
            long_sz = float(sides.get("long") or 0)
            short_sz = float(sides.get("short") or 0)
            if long_sz > 1e-9 and inst not in self._hedge_insts():
                self._close_long_full(inst)
            expected = float(local_short.get(inst) or 0)
            excess = short_sz - expected
            if excess <= 1e-6:
                continue
            if expected <= 1e-9:
                # Only skip while strategy mid-fill (grace + pending bc order).
                # Stuck pending alone must NOT protect a manual orphan forever.
                if self._inst_in_open_grace(inst) and self._has_strategy_pending_order(
                    inst
                ):
                    log.warning(
                        "orphan SHORT %s exch=%.4f mid-fill grace — skip flatten",
                        inst,
                        short_sz,
                    )
                    continue
                if self._inst_in_open_grace(inst):
                    log.warning(
                        "orphan SHORT %s exch=%.4f local=0 but open grace — skip",
                        inst,
                        short_sz,
                    )
                    continue
                log.warning(
                    "foreign/manual SHORT %s exch=%.4f local=0 — flatten all",
                    inst,
                    short_sz,
                )
                ok = self._flatten_orphan_short(inst, short_sz)
                if not ok:
                    log.error("failed flatten orphan SHORT %s", inst)
            else:
                log.warning(
                    "foreign/manual excess SHORT %s excess=%.4f (exch=%.4f local=%.4f) — reduce",
                    inst,
                    excess,
                    short_sz,
                    expected,
                )
                ok = self._close_inst(inst, sz=excess)
                if ok and self._inst_local_legs(inst):
                    reattach.add(inst)
                elif not ok:
                    log.error("failed reduce excess SHORT %s", inst)
        for inst in reattach:
            self._reattach_sl_remaining(inst)

    def _cancel_foreign_pending_orders(self) -> None:
        """Cancel live SWAP orders not tagged with strategy clOrdId prefix."""
        if self.cfg.dry_run:
            return
        try:
            resp = self.client.get_orders_pending(inst_type="SWAP")
        except Exception as e:
            log.warning("list pending orders: %s", e)
            return
        for o in resp.get("data") or []:
            cid = str(o.get("clOrdId") or "")
            if cid.startswith(PREFIX):
                continue
            inst = str(o.get("instId") or "")
            oid = str(o.get("ordId") or "")
            if not inst or not oid:
                continue
            try:
                self.client.cancel_order(inst, ord_id=oid)
                log.warning(
                    "canceled foreign pending %s ordId=%s clOrdId=%s",
                    inst,
                    oid,
                    cid or "-",
                )
            except Exception as e:
                log.error("cancel foreign pending %s %s: %s", inst, oid, e)

    def _shadow_leg_hit_sl(self, inst_id: str, entry: float, opened_ts: float) -> bool:
        sl_px = entry * (1.0 + float(self.cfg.sl_pct)) if entry > 0 else 0.0
        return self._leg_path_hit_sl(inst_id, entry, sl_px, opened_ts)

    def _resolve_due_shadows(self, current_session: Optional[str]) -> None:
        """Resolve shadow boards of the same hour when next board arrives (~24h)."""
        if not current_session:
            return
        suf = self._hour_suffix(current_session)
        if not suf:
            return
        due = [
            sk
            for sk, tr in list(self.state.session_track.items())
            if tr.get("shadow")
            and self._hour_suffix(sk) == suf
            and sk != current_session
        ]
        for sk in due:
            tr = self.state.session_track.get(sk) or {}
            opened_ts = float(tr.get("opened_ts") or 0)
            for leg in tr.get("legs") or []:
                if leg.get("done"):
                    continue
                inst = str(leg.get("inst_id") or "")
                entry = float(leg.get("entry") or 0)
                hit = self._shadow_leg_hit_sl(inst, entry, opened_ts)
                self._track_mark(sk, inst, hit_sl=hit)

    def _flatten_legs(self, legs: list[dict[str, Any]], reason: str) -> int:
        if not legs:
            return 0
        drop_ids = {id(x) for x in legs}
        n = 0
        remain: list[dict[str, Any]] = []
        touched: set[str] = set()
        for leg in self.state.open_legs:
            if id(leg) not in drop_ids:
                remain.append(leg)
                continue
            ok = self._close_inst(
                str(leg["inst_id"]),
                sz=float(leg.get("sz") or 0) or None,
            )
            n += int(ok)
            if not ok:
                remain.append(leg)
            else:
                # intentional flatten / max-hold → not counted as SL
                self._track_mark(str(leg.get("session_key") or ""), str(leg["inst_id"]), hit_sl=False)
                touched.add(str(leg["inst_id"]))
        self.state.open_legs = remain
        for inst in touched:
            if self._inst_local_legs(inst):
                self._reattach_sl_remaining(inst)
        log.info(
            "flatten reason=%s target=%s closed≈%s remain=%s",
            reason,
            [x.get("inst_id") for x in legs],
            n,
            len(remain),
        )
        return n

    def _flatten_session_legs(self, reason: str) -> int:
        """Close all tracked legs (legacy / emergency)."""
        return self._flatten_legs(list(self.state.open_legs), reason)

    def _flatten_same_hour_stale(self, session: str) -> int:
        """Close prior boards of the *same* BJ hour only (~24h hold). Keep other hour."""
        suf = self._hour_suffix(session)
        if not suf:
            return 0
        stale = [
            leg
            for leg in self.state.open_legs
            if self._hour_suffix(str(leg.get("session_key") or "")) == suf
            and str(leg.get("session_key") or "") != session
        ]
        return self._flatten_legs(stale, "next_same_hour_board")

    def _near_window_end(self, now: Optional[datetime] = None) -> bool:
        """Entry window is minute 0..7; near end → may lock failed session."""
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        return int(dt.minute) >= 7

    def tick(self, *, board: dict[str, Any] | None = None) -> dict[str, Any]:
        """One strategy step. Optional shared `board` (multi-account) skips re-fetch."""
        now = datetime.now(BJ)
        eq = self._equity()
        avail = 0.0 if self.cfg.dry_run else self._avail_usdt()
        mode_ok = self._refresh_account_mode()
        # Never sync/flatten while position mode is unknown — wrong mode can
        # drop all local legs then wipe exchange shorts as "orphans".
        if not self.cfg.dry_run and self.cfg.require_hedge and not mode_ok:
            out = {
                "ts_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
                "equity": round(eq, 4),
                "avail": round(avail, 4),
                "session": self._session_key(now),
                "open_legs": len(self.state.open_legs),
                "pos_mode": self._pos_mode,
                "action": "wait_hedge",
                "reason": "account_config_unavailable",
                "legs": self.state.open_legs,
            }
            self.state.last_action = "wait_hedge"
            self._commit(out)
            return out
        self._sync_open_from_exchange()
        # Cancel non-strategy pending first so manual limits cannot block flatten
        self._cancel_foreign_pending_orders()
        self._flatten_foreign_positions()
        self._funding_hedge_tick()
        self._ensure_open_legs_have_sl()

        # max-hold safety — only aged legs (do not touch the other hour)
        aged = [
            leg
            for leg in self.state.open_legs
            if time.time() - float(leg.get("opened_ts") or 0) >= float(self.cfg.max_hold_sec)
        ]
        if aged:
            self._flatten_legs(aged, "max_hold")

        session = self._session_key(now)
        # Flatten due boards BEFORE wait_funds / wait_hedge so equity blips cannot skip exits
        if session and self.state.open_legs:
            self._flatten_same_hour_stale(session)
        if session:
            self._resolve_due_shadows(session)

        # Refresh after flatten — freed margin must count toward this window's sizing
        if not self.cfg.dry_run:
            eq = self._equity()
            avail = self._avail_usdt()

        cool_blocked, past5 = self._cool_blocked()
        self._prune_sl_inst_cool(now.timestamp())
        cool_n = len(self.state.sl_inst_cool_until or {})
        out: dict[str, Any] = {
            "ts_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
            "equity": round(eq, 4),
            "avail": round(avail, 4),
            "session": session,
            "open_legs": len(self.state.open_legs),
            "lever": self.cfg.lever,
            "sl_pct": self.cfg.sl_pct,
            "dry_run": self.cfg.dry_run,
            "pos_mode": self._pos_mode,
            "cool_enabled": bool(self.cfg.cool_enabled),
            "cool_past5_sl": float(self.cfg.cool_past5_sl),
            "past5_sl_rate": None if past5 is None else round(past5, 4),
            "cool_blocked": bool(cool_blocked),
            "sl_inst_cool_enabled": bool(self.cfg.sl_inst_cool_enabled),
            "sl_inst_cool_sec": float(self.cfg.sl_inst_cool_sec or 0),
            "sl_inst_cool_n": cool_n,
            "funding_filter_enabled": bool(self.cfg.funding_filter_enabled),
            "funding_min_rate": float(self.cfg.funding_min_rate),
            "deny_skip_enabled": bool(self.cfg.deny_skip_enabled),
            "deny_n": len(self._deny_set()) if self.cfg.deny_skip_enabled else 0,
            "session_sl_n": len(self.state.session_sl_history or []),
            "anytime_board": bool(self.cfg.anytime_board),
            "max_slots": int(self.cfg.max_slots),
            "max_hold_sec": float(self.cfg.max_hold_sec or 0),
            "max_hold_h": round(float(self.cfg.max_hold_sec or 0) / 3600.0, 2),
            "tp_pct": float(self.cfg.tp_pct or 0),
            "funding_hedge_n": len(self.state.funding_hedges or {}),
            "funding_hedge_enabled": bool(self.cfg.funding_hedge_enabled),
        }

        if not self.cfg.dry_run and eq < 50:
            out.update({"action": "wait_funds", "reason": f"equity={eq:.4f}"})
            self.state.last_action = "wait_funds"
            self._commit(out)
            return out

        if (
            not self.cfg.dry_run
            and self.cfg.require_hedge
            and self._pos_mode != "long_short_mode"
        ):
            out.update(
                {
                    "action": "wait_hedge",
                    "reason": f"pos_mode={self._pos_mode} need long_short_mode",
                }
            )
            self.state.last_action = "wait_hedge"
            self._commit(out)
            return out

        if session is None:
            out.update({"action": "idle", "reason": "outside_entry_window"})
            self.state.last_action = "idle"
            self._commit(out)
            return out

        if (not bool(self.cfg.no_entry_window)) and session in self.state.sessions_done:
            # already entered / cool-skipped this session (ignored when no_entry_window)
            out.update({"action": "hold", "reason": f"session_done={session}", "legs": self.state.open_legs})
            self.state.last_action = "hold"
            self._commit(out)
            return out

        # Enter (shared board from multi runner avoids N× full-ticker latency)
        if board is None:
            board = self._snap_board()
        picks = self._pick_shorts(board)
        if not picks:
            out.update(
                {
                    "action": "skip",
                    "reason": "no_qualified_losers",
                    "n_elig": len(board.get("rets") or {}),
                }
            )
            self.state.last_action = "skip"
            # Retry within window; only lock near window end
            if self._near_window_end(now):
                self._mark_session_done(session)
            self._commit(out)
            return out

        # Cool-off: skip live entry but shadow-track picks so past5 can roll forward
        if cool_blocked:
            shadow_legs = []
            for inst, last, rr in picks:
                sl_px = self._round_px(inst, last * (1.0 + float(self.cfg.sl_pct)))
                tp_px = self._tp_px(last, inst) or 0.0
                shadow_legs.append(
                    {
                        "inst_id": inst,
                        "entry": last,
                        "sl": sl_px,
                        "tp": tp_px,
                        "rank_ret": rr,
                        "session_key": session,
                    }
                )
            self._track_register(session, shadow_legs, shadow=True)
            self._mark_session_done(session)
            self.state.last_action = "cool_skip"
            out.update(
                {
                    "action": "cool_skip",
                    "reason": f"past5_sl_rate={past5:.3f}>={self.cfg.cool_past5_sl}",
                    "picks": [{"inst": i, "px": p, "ret": r} for i, p, r in picks],
                    "shadow": True,
                }
            )
            log.warning(
                "COOL SKIP session=%s past5_sl=%.3f threshold=%.2f picks=%s",
                session,
                past5 or 0.0,
                self.cfg.cool_past5_sl,
                [x[0] for x in picks],
            )
            self._commit(out)
            return out

        opened: list[dict[str, Any]] = []
        anytime = bool(self.cfg.anytime_board)
        max_slots = max(1, int(self.cfg.max_slots))
        top_n = max(1, int(self.cfg.top_n))
        held_all = {str(x.get("inst_id")) for x in self.state.open_legs}
        already_sess = {
            str(x.get("inst_id"))
            for x in self.state.open_legs
            if str(x.get("session_key") or "") == session
        }
        if anytime:
            # Global 6-slot book: skip any already-held inst; fill free slots from TopN board
            free_slots = max(0, max_slots - len(self.state.open_legs))
            pending = [
                (i, p, r) for i, p, r in picks if i not in held_all
            ][: min(free_slots, top_n)]
            slots_left = free_slots
        else:
            already = already_sess
            slots_left = max(0, top_n - len(already))
            pending = [(i, p, r) for i, p, r in picks if i not in already][:slots_left]

        if not pending and (already_sess if not anytime else held_all):
            # Nothing new to open this hour
            if anytime and slots_left <= 0:
                self._mark_session_done(session)
            elif already_sess:
                self._mark_session_done(session)
            self.state.last_action = "hold"
            out.update(
                {
                    "action": "hold",
                    "reason": (
                        f"slots_full={max_slots}"
                        if anytime and slots_left <= 0
                        else f"session_partial_complete={session}"
                    ),
                    "legs": self.state.open_legs,
                }
            )
            self._commit(out)
            return out
        if slots_left <= 0:
            self._mark_session_done(session)
            self.state.last_action = "hold"
            out.update(
                {
                    "action": "hold",
                    "reason": (
                        f"max_slots_full={max_slots}"
                        if anytime
                        else f"session_top_n_full={session}"
                    ),
                    "legs": self.state.open_legs,
                }
            )
            self._commit(out)
            return out

        n_pending = len(pending)
        n_win_day = self._windows_per_day()
        n_win_left = self._windows_remaining(now)
        if not self.cfg.dry_run and avail < 0:
            out.update({"action": "wait_avail", "reason": "availEq_lookup_failed"})
            self.state.last_action = "wait_avail"
            self._commit(out)
            return out
        # Anytime: one slot budget per new leg. Legacy: window budget / top_n.
        slot_budget = self._margin_budget(
            eq, avail=avail if avail >= 0 else None, now=now
        )
        if anytime:
            margin_each = slot_budget
            n_pick_size = 1
        else:
            margin_each = slot_budget / max(top_n, 1)
            n_pick_size = top_n
        log.info(
            "size plan session=%s anytime=%s eq=%.2f avail=%.2f slots=%s/%s "
            "win_day=%s win_left=%s slot_budget=%.2f margin/leg=%.2f "
            "top_n=%s pending=%s held=%s",
            session,
            anytime,
            eq,
            avail,
            len(self.state.open_legs),
            max_slots,
            n_win_day,
            n_win_left,
            slot_budget,
            margin_each,
            top_n,
            n_pending,
            sorted(held_all),
        )
        for i, (inst, last, rr) in enumerate(pending):
            try:
                avail_now = self._avail_usdt() if not self.cfg.dry_run else avail
                if not self.cfg.dry_run and avail_now < 0:
                    log.warning("skip %s: availEq lookup failed", inst)
                    continue
                remaining = max(1, n_pending - i)
                margin = min(margin_each, (max(avail_now, 0.0) * 0.90) / remaining)
                if margin < 1.0:
                    log.warning("skip %s: avail margin too low avail=%.2f", inst, avail_now)
                    continue
                sz = self._size(
                    inst,
                    last,
                    n_pick_size,
                    equity=eq,
                    margin_usdt=margin,
                    avail=avail_now,
                )
            except Exception as e:
                log.error("size %s: %s", inst, e)
                continue
            if sz <= 0:
                continue
            leg = self._place_short(inst, last, sz, session)
            if leg:
                d = asdict(leg)
                opened.append(d)
                self.state.open_legs.append(d)
                try:
                    self._save_state()
                except Exception as e:
                    log.warning("save after open %s: %s", inst, e)

        sess_legs = [
            x
            for x in self.state.open_legs
            if str(x.get("session_key") or "") == session
        ]
        if sess_legs:
            self._track_register(session, sess_legs, shadow=False)

        if opened:
            self._ensure_open_legs_have_sl()

        if anytime:
            # Done this hour once we attempted board fill (or slots full / near end)
            slots_now = len(self.state.open_legs)
            complete = slots_now >= max_slots or bool(sess_legs) or bool(opened)
            if complete or self._near_window_end(now):
                self._mark_session_done(session)
                self.state.last_action = "entered" if (sess_legs or opened) else "enter_fail"
            elif opened:
                self.state.last_action = "entered_partial"
                self.state.last_session_key = ""
            else:
                self.state.last_action = "enter_fail"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                else:
                    self.state.last_session_key = ""
        else:
            complete = len(sess_legs) >= top_n
            if complete or (sess_legs and self._near_window_end(now)):
                self._mark_session_done(session)
                self.state.last_action = "entered" if sess_legs else "enter_fail"
            elif sess_legs:
                self.state.last_action = "entered_partial"
                self.state.last_session_key = ""
            else:
                self.state.last_action = "enter_fail"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                else:
                    self.state.last_session_key = ""

        out.update(
            {
                "action": self.state.last_action,
                "picks": [{"inst": i, "px": p, "ret": r} for i, p, r in picks],
                "opened": opened,
                "session_legs": len(sess_legs),
                "pending_left": max(
                    0,
                    (
                        max_slots - len(self.state.open_legs)
                        if anytime
                        else top_n - len(sess_legs)
                    ),
                ),
                "avail": round(
                    (self._avail_usdt() if not self.cfg.dry_run else avail), 4
                ),
            }
        )
        self._commit(out)
        return out

    def run_forever(self, stop_flag: Optional[Callable[[], bool]] = None) -> None:
        if not self.cfg.dry_run:
            block = self.preflight_failed()
            if block:
                log.error("preflight blocked: %s", block)
                raise RuntimeError(block)
        log.info(
            "board crush live start account=%s anytime=%s hours=%s slots=%s top_n=%s "
            "lever=%s sl=%s%% tp=%s%% margin=%s dry=%s cool=%s@%.0f%% sl_inst_cool=%ss",
            self.cfg.account_id or "-",
            self.cfg.anytime_board,
            self.cfg.bj_hours if not self.cfg.anytime_board else "0-23",
            self.cfg.max_slots,
            self.cfg.top_n,
            self.cfg.lever,
            self.cfg.sl_pct * 100,
            (self.cfg.tp_pct or 0) * 100,
            self.cfg.max_margin_usdt,
            self.cfg.dry_run,
            self.cfg.cool_enabled,
            float(self.cfg.cool_past5_sl) * 100,
            int(self.cfg.sl_inst_cool_sec) if self.cfg.sl_inst_cool_enabled else 0,
        )
        while True:
            if stop_flag and stop_flag():
                log.warning("stop flag")
                break
            try:
                out = self.tick()
                log.info(
                    "tick account=%s action=%s session=%s open=%s eq=%s",
                    self.cfg.account_id or "-",
                    out.get("action"),
                    out.get("session"),
                    out.get("open_legs"),
                    out.get("equity"),
                )
            except Exception as e:
                log.exception("tick error: %s", e)
                self.state.last_error = str(e)[:200]
                self._save_state()
            time.sleep(max(5.0, float(self.cfg.poll_sec)))
