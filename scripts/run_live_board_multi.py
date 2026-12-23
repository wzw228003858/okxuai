#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单进程多账号 · 打榜 Crush F 实盘（默认实盘路径）。

用法:
  双击 OKXUAI.exe →「启动实盘」
  或无界面: OKXUAI.exe --live-board

账号: accounts/*.env（1 个=单号）；无则回退根目录 .env。
不要用 accounts/default.env。
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
import threading

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_board_crush import (  # noqa: E402
    BJ,
    HOUR_MS,
    LiveBoardCrushTrader,
    _bj_hour_open_ms,
    _board_is_final_1h,
    _board_rank_hour_key,
    account_runs_dir,
    assert_unique_account_state_dirs,
    config_from_recommend,
)
from okxuai.lockfile import ProcessLock, acquire_board_live_lock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402

log = logging.getLogger("okxuai.live_board_multi")

# Reserved: chart/root .env uses id "default"
_RESERVED_ACCOUNT_STEMS = frozenset({"default", "_root"})
# Cap concurrent account ticks (OKX I/O bound). Low-spec VPS uses 1 via runtime_limits.
_DEFAULT_MAX_WORKERS = 8


def _default_tick_workers() -> int:
    # Always parallel across accounts (do not collapse to 1 on low-spec VPS).
    return _DEFAULT_MAX_WORKERS


def _env_bool(v: str | None, default: bool = False) -> bool:
    if v is None:
        return default
    return str(v).strip().lower() in {"yes", "1", "true", "y", "on"}


def _ov_from_env(env: dict[str, str]) -> dict[str, Any]:
    ov: dict[str, Any] = {}
    if "BOARD_MAX_MARGIN_USDT" in env:
        try:
            m = float(env.get("BOARD_MAX_MARGIN_USDT") or 0)
            ov["max_margin_usdt"] = m
            if m > 0:
                ov["seed_equity"] = m
        except ValueError:
            pass
    if env.get("BOARD_LEVER"):
        try:
            ov["lever"] = float(env["BOARD_LEVER"])
        except ValueError:
            pass
    if "BOARD_TP" in env:
        try:
            ov["tp_pct"] = float(env.get("BOARD_TP") or 0)
        except ValueError:
            pass
    if "BOARD_ANYTIME" in env:
        v = str(env.get("BOARD_ANYTIME") or "").strip().lower()
        ov["anytime_board"] = v in {"1", "true", "yes", "on"}
    # Per-account reverse fill on shared D plan (D short X → this account long X).
    if "BOARD_BJ01_INVERT_ENTRY" in env:
        v = str(env.get("BOARD_BJ01_INVERT_ENTRY") or "").strip().lower()
        ov["bj01_invert_entry"] = v in {"1", "true", "yes", "on"}
    if env.get("BOARD_MAX_SLOTS"):
        try:
            ov["max_slots"] = int(float(env["BOARD_MAX_SLOTS"]))
        except ValueError:
            pass
    if env.get("BOARD_MAX_HOLD_H") is not None:
        try:
            h = float(env.get("BOARD_MAX_HOLD_H") or 18)
            if h > 0:
                ov["max_hold_h"] = h
                ov["max_hold_sec"] = h * 3600.0
        except ValueError:
            pass
    elif env.get("BOARD_MAX_HOLD_SEC") is not None:
        try:
            sec = float(env.get("BOARD_MAX_HOLD_SEC") or 0)
            if sec > 0:
                ov["max_hold_sec"] = sec
        except ValueError:
            pass
    if "BOARD_DENY" in env:
        v = str(env.get("BOARD_DENY") or "").strip().lower()
        ov["deny_skip_enabled"] = v in {"1", "true", "yes", "on"}
    if "BOARD_TP_SL_LIMIT" in env:
        v = str(env.get("BOARD_TP_SL_LIMIT") or "").strip().lower()
        ov["tp_sl_limit_ord"] = v in {"1", "true", "yes", "on", "limit"}
        if v in {"0", "false", "no", "off", "market"}:
            ov["tp_sl_limit_ord"] = False
    if "BOARD_TP_SL_CHASE" in env:
        v = str(env.get("BOARD_TP_SL_CHASE") or "").strip().lower()
        ov["tp_sl_trigger_chase"] = v in {"1", "true", "yes", "on"}
        if v in {"0", "false", "no", "off"}:
            ov["tp_sl_trigger_chase"] = False
    if "BOARD_SL_SOFT" in env:
        v = str(env.get("BOARD_SL_SOFT") or "").strip().lower()
        ov["sl_soft_market"] = v in {"1", "true", "yes", "on"}
        if v in {"0", "false", "no", "off"}:
            ov["sl_soft_market"] = False
    if env.get("BOARD_TP_LIMIT_STAGGER_TICKS") is not None:
        try:
            ov["tp_limit_stagger_ticks"] = max(
                0, int(float(env.get("BOARD_TP_LIMIT_STAGGER_TICKS") or 0))
            )
        except ValueError:
            pass
    if env.get("BOARD_TP_LIMIT_STAGGER_SLOT") is not None:
        try:
            ov["tp_limit_stagger_slot"] = int(
                float(env.get("BOARD_TP_LIMIT_STAGGER_SLOT") or -1)
            )
        except ValueError:
            pass
    if env.get("BOARD_TP_LIMIT_SPLIT") is not None:
        try:
            ov["tp_limit_split_n"] = max(
                1, int(float(env.get("BOARD_TP_LIMIT_SPLIT") or 1))
            )
        except ValueError:
            pass
    if env.get("BOARD_TP_LIMIT_SPLIT_TICKS") is not None:
        try:
            ov["tp_limit_split_ticks"] = max(
                1, int(float(env.get("BOARD_TP_LIMIT_SPLIT_TICKS") or 1))
            )
        except ValueError:
            pass
    if env.get("BOARD_TP_LIMIT_BAND_PCT") is not None:
        try:
            ov["tp_limit_band_pct"] = max(
                0.0, float(env.get("BOARD_TP_LIMIT_BAND_PCT") or 0)
            )
        except ValueError:
            pass
    if env.get("BOARD_TP_PULLBACK_PCT") is not None:
        try:
            ov["tp_pullback_pct"] = max(
                0.0, float(env.get("BOARD_TP_PULLBACK_PCT") or 0)
            )
        except ValueError:
            pass
    if env.get("BOARD_MIN_LIST_AGE_DAYS") is not None:
        try:
            ov["min_list_age_days"] = float(env.get("BOARD_MIN_LIST_AGE_DAYS") or 0)
        except ValueError:
            pass
    if "BOARD_COOL" in env:
        v = str(env.get("BOARD_COOL") or "").strip().lower()
        ov["cool_enabled"] = v in {"1", "true", "yes", "on"}
    if "BOARD_FUNDING" in env:
        v = str(env.get("BOARD_FUNDING") or "").strip().lower()
        ov["funding_filter_enabled"] = v in {"1", "true", "yes", "on"}
    if "BOARD_FUND_HEDGE" in env:
        v = str(env.get("BOARD_FUND_HEDGE") or "").strip().lower()
        ov["funding_hedge_enabled"] = v in {"1", "true", "yes", "on"}
    if "BOARD_SL_COOL_SEC" in env:
        try:
            sec = float(env.get("BOARD_SL_COOL_SEC") or 0)
            ov["sl_inst_cool_sec"] = sec
            ov["sl_inst_cool_enabled"] = sec > 0
        except ValueError:
            pass
    if "BOARD_NO_WINDOW" in env:
        v = str(env.get("BOARD_NO_WINDOW") or "").strip().lower()
        ov["no_entry_window"] = v in {"1", "true", "yes", "on"}
    elif env.get("BOARD_ENTRY_WINDOW_SEC"):
        try:
            ov["entry_window_sec"] = int(float(env["BOARD_ENTRY_WINDOW_SEC"]))
        except ValueError:
            pass
    if env.get("BOARD_ENTRY_BLOCK_LAST_SEC") is not None:
        try:
            ov["entry_block_last_sec"] = int(float(env.get("BOARD_ENTRY_BLOCK_LAST_SEC") or 0))
        except ValueError:
            pass
    if env.get("BOARD_POLL_SEC"):
        try:
            ov["poll_sec"] = float(env["BOARD_POLL_SEC"])
        except ValueError:
            pass
    if "BOARD_CONSEC_SL" in env:
        v = str(env.get("BOARD_CONSEC_SL") or "").strip().lower()
        ov["consec_sl_enabled"] = v in {"1", "true", "yes", "on"}
    if env.get("BOARD_CONSEC_SL_CAP") is not None:
        try:
            ov["consec_sl_cap"] = int(float(env.get("BOARD_CONSEC_SL_CAP") or 3))
        except ValueError:
            pass
    if env.get("BOARD_CONSEC_SL_COOL_H") is not None:
        try:
            ov["consec_sl_cool_sec"] = float(env.get("BOARD_CONSEC_SL_COOL_H") or 12) * 3600.0
        except ValueError:
            pass
    if "BOARD_CONSEC_SL_FLAT" in env:
        v = str(env.get("BOARD_CONSEC_SL_FLAT") or "").strip().lower()
        ov["consec_sl_flat"] = v in {"1", "true", "yes", "on"}
    if "BOARD_DAY_MELT" in env:
        v = str(env.get("BOARD_DAY_MELT") or "").strip().lower()
        if v in {"", "0", "off", "false", "no"}:
            ov["daily_loss_enabled"] = False
            ov["daily_loss_frac"] = 0.0
        else:
            try:
                ov["daily_loss_frac"] = float(v)
                ov["daily_loss_enabled"] = float(v) > 0
            except ValueError:
                pass
    if "BOARD_DAY_MELT_CROSS_DAY" in env:
        v = str(env.get("BOARD_DAY_MELT_CROSS_DAY") or "").strip().lower()
        ov["daily_loss_cross_day"] = v in {"1", "true", "yes", "on"}
    if "BOARD_TREND_DIR" in env:
        v = str(env.get("BOARD_TREND_DIR") or "").strip().lower()
        ov["trend_dir_enabled"] = v in {"1", "true", "yes", "on"}
    if env.get("BOARD_TREND_INST"):
        ov["trend_inst"] = str(env.get("BOARD_TREND_INST") or "").strip()
    if env.get("BOARD_TREND_BULL_MODE"):
        ov["trend_bull_mode"] = str(env.get("BOARD_TREND_BULL_MODE") or "").strip().lower()
    if env.get("BOARD_TREND_RULE"):
        ov["trend_regime_rule"] = str(env.get("BOARD_TREND_RULE") or "").strip().lower()
    if "BOARD_TOP_N_ALL_ABS" in env:
        v = str(env.get("BOARD_TOP_N_ALL_ABS") or "").strip().lower()
        ov["require_top_n_all_abs"] = v in {"1", "true", "yes", "on"}
    if "BOARD_DISPLACE" in env:
        v = str(env.get("BOARD_DISPLACE") or "").strip().lower()
        ov["board_displace_filter"] = v in {"1", "true", "yes", "on"}
    if "BOARD_FREEZE_HOUR" in env:
        v = str(env.get("BOARD_FREEZE_HOUR") or "").strip().lower()
        ov["board_freeze_hour"] = v in {"1", "true", "yes", "on"}
    if "BOARD_RANK_1H" in env:
        v = str(env.get("BOARD_RANK_1H") or "").strip().lower()
        ov["board_rank_1h"] = v in {"1", "true", "yes", "on"}
    if "BOARD_FULLBOOK_LOSS" in env:
        v = str(env.get("BOARD_FULLBOOK_LOSS") or "").strip().lower()
        if v in {"", "0", "off", "false", "no"}:
            ov["fullbook_loss_enabled"] = False
        else:
            try:
                ov["fullbook_loss_frac"] = float(v)
                ov["fullbook_loss_enabled"] = float(v) > 0
            except ValueError:
                ov["fullbook_loss_enabled"] = v in {"1", "true", "yes", "on"}
    if "BOARD_FULLBOOK_LOSS_FLAT" in env:
        v = str(env.get("BOARD_FULLBOOK_LOSS_FLAT") or "").strip().lower()
        ov["fullbook_loss_flat"] = v in {"1", "true", "yes", "on"}
    if env.get("BOARD_FULLBOOK_LOSS_HOLD_SEC") is not None:
        try:
            ov["fullbook_loss_hold_sec"] = float(
                env.get("BOARD_FULLBOOK_LOSS_HOLD_SEC") or 3600
            )
        except ValueError:
            pass
    streak_raw = env.get("BOARD_LOSS_STREAK")
    if streak_raw is None:
        streak_raw = env.get("BOARD_LS_STREAK")
    if streak_raw is not None:
        try:
            cap = int(float(streak_raw or 0))
            ov["loss_day_streak_cap"] = cap
            ov["loss_day_streak_enabled"] = cap > 0
        except ValueError:
            pass
    if "BOARD_LOSS_STREAK_FLAT" in env:
        v = str(env.get("BOARD_LOSS_STREAK_FLAT") or "").strip().lower()
        ov["loss_day_streak_flat"] = v in {"1", "true", "yes", "on"}
    if env.get("BOARD_SL_SOFT_CAP") is not None:
        try:
            cap = int(float(env.get("BOARD_SL_SOFT_CAP") or 0))
            ov["daily_sl_soft_cap"] = cap
            ov["daily_sl_soft_enabled"] = cap > 0
        except ValueError:
            pass
    if env.get("BOARD_SL_SOFT_MULT") is not None:
        try:
            ov["daily_sl_soft_mult"] = float(env.get("BOARD_SL_SOFT_MULT") or 0.5)
        except ValueError:
            pass
    # board_crush: clear inherited MAX_MARGIN from other strategies unless explicit
    strat = (env.get("OKXUAI_STRATEGY") or "").strip().lower()
    if strat in {"", "board_crush", "board-crush", "f"} and "BOARD_MAX_MARGIN_USDT" not in env:
        ov.setdefault("max_margin_usdt", 0.0)
    return ov


def _client_from_env(env: dict[str, str], *, dry: bool) -> OkxClient:
    key = env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or ("x" if dry else "")
    secret = env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or ("y" if dry else "")
    phrase = env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ("z" if dry else "")
    if not dry and not (key and secret and phrase):
        raise SystemExit("缺少实盘 API 密钥")
    demo = (env.get("OKX_MODE") or "live").strip().lower() == "demo"
    if demo and not dry:
        log.warning("OKX_MODE=demo — simulated trading API")
    return OkxClient(
        key,
        secret,
        phrase,
        base_url=(env.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=demo,
    )


def discover_account_envs(accounts_dir: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if accounts_dir.is_dir():
        for p in sorted(accounts_dir.glob("*.env")):
            if p.name.startswith("_") or p.name.startswith("."):
                continue
            stem = p.stem.strip()
            if stem.lower() in _RESERVED_ACCOUNT_STEMS:
                log.warning(
                    "跳过 %s：账号 id「%s」保留给根目录 .env，请改名为 acc1.env 等",
                    p.name,
                    stem,
                )
                continue
            found.append((stem, p))
    if found:
        return found
    # 单账号 = 多账号只有 1 个：accounts 为空时回退根目录 .env（state 写在 runs/）
    root_env = app_root() / ".env"
    if root_env.exists():
        log.info("accounts/ 无有效 env → 使用根目录 .env（单账号）")
        return [("", root_env)]
    return []


def _api_key_fingerprint(env: dict[str, str]) -> str:
    return (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()


def build_trader(account_id: str, env_path: Path, *, dry: bool) -> LiveBoardCrushTrader:
    raw = dotenv_values(env_path)
    env = {str(k): str(v) for k, v in raw.items() if k and v is not None}
    if not dry and not _env_bool(env.get("CONFIRM_LIVE")):
        raise SystemExit(f"[{account_id or 'default'}] 请在 {env_path.name} 设置 CONFIRM_LIVE=yes")
    ov = _ov_from_env(env)
    ov["dry_run"] = dry
    ov["account_id"] = account_id
    cfg = config_from_recommend(**ov)
    client = _client_from_env(env, dry=dry)
    tr = LiveBoardCrushTrader(client, cfg)
    # So BOARD_MAX_ORDER_SZ etc. apply per account (not only root process env)
    tr._env_overrides = {
        k: v
        for k, v in env.items()
        if k.startswith("BOARD_") or k in {"OKX_MAX_ORDER_SZ", "OKX_BASE_URL"}
    }
    tr._api_key_fp = _api_key_fingerprint(env)  # type: ignore[attr-defined]
    return tr


def assert_unique_api_keys(traders: list[LiveBoardCrushTrader]) -> None:
    """Refuse to run two accounts that share the same OKX API key."""
    seen: dict[str, str] = {}
    for tr in traders:
        fp = str(getattr(tr, "_api_key_fp", "") or "").strip()
        if not fp:
            continue
        aid = tr.cfg.account_id or "default"
        if fp in seen:
            raise SystemExit(
                f"重复 API Key：账号「{aid}」与「{seen[fp]}」使用同一密钥。"
                "并行实盘会互踩仓位，请删掉重复 env 或换不同 Key。"
            )
        seen[fp] = aid


def seconds_until_bj_hour_open(*, pad_sec: float = 0.05) -> float:
    """Seconds until just after the next BJ hour open (for immediate freeze bake)."""
    now = datetime.now(BJ)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return max(0.0, (nxt - now).total_seconds()) + max(0.0, float(pad_sec))


def next_bj_hour_open(*, pad_sec: float = 0.0) -> datetime:
    """Absolute BJ datetime of the next hour open (+ optional pad)."""
    now = datetime.now(BJ)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return nxt + timedelta(seconds=max(0.0, float(pad_sec)))


def sleep_until_bj(
    when: datetime,
    *,
    stop_flag: Callable[[], bool] | None = None,
    chunk_sec: float = 0.05,
    spin_sec: float = 0.015,
) -> bool:
    """Sleep until BJ ``when`` with chunked waits (Windows-safe).

    One long ``time.sleep`` / ``Event.wait`` can overshoot by 1–2s under load.
    Re-check the clock every ``chunk_sec``; spin the last ``spin_sec``.
    Return True if ``stop_flag`` tripped before the deadline.
    """
    chunk = max(0.01, float(chunk_sec))
    spin = max(0.0, float(spin_sec))
    while True:
        if stop_flag is not None and stop_flag():
            return True
        delay = (when - datetime.now(BJ)).total_seconds()
        if delay <= 0:
            return False
        if delay <= spin:
            while datetime.now(BJ) < when:
                if stop_flag is not None and stop_flag():
                    return True
            return False
        time.sleep(min(chunk, delay - spin))


def sleep_if_near_hour_boundary(
    *,
    guard_sec: float = 8.0,
    pad_sec: float = 0.05,
    stop_flag: Callable[[], bool] | None = None,
) -> bool:
    """If we are about to straddle :00, sleep until just after the hour.

    A tick that starts a few seconds before :00 still sees last hour's freeze
    as ready, so the multi runner skips the shared snap. 19:00 started at
    18:59:56 (4s early) — 1.5s guard was not enough. Return True if we slept.
    """
    until = seconds_until_bj_hour_open(pad_sec=0.0)
    if not (0.0 < until <= float(guard_sec)):
        return False
    wait = until + max(0.0, float(pad_sec))
    log.info(
        "skip tick straddle — sleep %.3fs (until_h=%.3fs pad=%.2f)",
        wait,
        until,
        pad_sec,
    )
    sleep_until_bj(
        next_bj_hour_open(pad_sec=pad_sec),
        stop_flag=stop_flag,
    )
    return True


def seconds_until_bj_hour_stage() -> float:
    """Seconds until the pre-hour local 1H scan window (default T−210)."""
    try:
        from okxuai.live_board_crush import board_stage_pre_sec

        st = float(board_stage_pre_sec())
    except Exception:
        st = 210.0
    return seconds_until_bj_hour_open(pad_sec=0.0) - max(15.0, st)


def poll_sleep_sec(poll: float, elapsed: float, *, hour_pad: float = 0.05) -> float:
    """Remaining poll sleep, capped so we wake at T-90s (stage) and BJ :00 (freeze).

    Mid-hour: same as ``max(1.0, poll - elapsed)``.
    """
    rem = float(poll) - float(elapsed)
    until_h = seconds_until_bj_hour_open(pad_sec=0.0)
    until_st = seconds_until_bj_hour_stage()
    # Wake to pre-scan local 1H.
    if 0.0 < until_st <= max(rem, 0.0) + 1.0:
        return max(0.05, until_st)
    # Already in the pre-hour window: sleep until :00 (stage should be done).
    if until_st <= 0.0 < until_h:
        return max(0.05, until_h + max(0.0, float(hour_pad)))
    # Wake for hour bake when the next :00 arrives before the normal poll wake.
    if 0.0 < until_h <= max(rem, 0.0) + 1.0:
        return max(0.05, until_h + max(0.0, float(hour_pad)))
    return max(1.0, rem)


def sleep_for_poll(
    poll: float,
    elapsed: float,
    *,
    stop_wait: Callable[[float], bool] | None = None,
    hour_pad: float = 0.05,
    stop_flag: Callable[[], bool] | None = None,
) -> None:
    """Sleep until next poll tick or BJ hour-open (whichever first).

    Hour-open / stage wakes use chunked BJ-deadline sleep so Windows cannot
    overshoot a single long ``time.sleep`` by ~1–2s past :00.
    """
    rem = float(poll) - float(elapsed)
    until_h = seconds_until_bj_hour_open(pad_sec=0.0)
    until_st = seconds_until_bj_hour_stage()
    hour_wake = 0.0 < until_h <= max(rem, 0.0) + 1.0
    stage_wake = 0.0 < until_st <= max(rem, 0.0) + 1.0
    # Pre-hour window also targets :00 even when until_h > rem (silent path).
    hour_target = bool(until_st <= 0.0 < until_h) or hour_wake
    sec = poll_sleep_sec(poll, elapsed, hour_pad=hour_pad)
    if stage_wake and not hour_target:
        log.info("poll sleep %.2fs (pre-hour stage wake)", sec)
    elif hour_target:
        log.info("poll sleep %.2fs (hour-open wake → freeze)", sec)
    if hour_target:
        # Never hand hour-open to stop_wait / one-shot sleep — those overshoot.
        sleep_until_bj(
            next_bj_hour_open(pad_sec=hour_pad),
            stop_flag=stop_flag,
        )
        return
    if stage_wake:
        sleep_until_bj(
            datetime.now(BJ) + timedelta(seconds=float(sec)),
            stop_flag=stop_flag,
        )
        return
    if stop_wait is not None:
        stop_wait(sec)
        return
    # Mid-hour: deadline chunked too (same Windows overshoot class).
    sleep_until_bj(
        datetime.now(BJ) + timedelta(seconds=float(sec)),
        stop_flag=stop_flag,
        spin_sec=0.0,
    )


def _may_need_entry_board(tr: LiveBoardCrushTrader, now: datetime) -> bool:
    session = tr._session_key(now)
    if session is None:
        return False
    # no_entry_window: ignore session_done so TP empty slots still share board
    if (not bool(getattr(tr.cfg, "no_entry_window", False))) and session in tr.state.sessions_done:
        return False
    # Need shared snap to install freeze even in last-N block window
    # (opens are still blocked inside tick after freeze is ready).
    if bool(getattr(tr.cfg, "board_freeze_hour", False)):
        try:
            hk, _ = _bj_hour_open_ms(now)
            fr = tr._rank_freeze if isinstance(tr._rank_freeze, dict) else {}
            want_kind = tr._want_freeze_kind()
            if (
                tr._rank_freeze_key != hk
                or str(fr.get("kind") or "") != want_kind
                or not fr.get("rets")
            ):
                return True
        except Exception:
            return True
    if tr._entry_block_last_active(now):
        return False
    return True


def retry_immediately_for_hour_freeze(
    results: list[tuple[str, dict[str, Any] | None, BaseException | None]],
    *,
    now: datetime | None = None,
) -> bool:
    """True → skip the 30s poll: hour-open freeze not installed yet, tick again.

    Only in the first 25s of a BJ hour (same window as pre-hour stage handoff).
    """
    now = now or datetime.now(BJ)
    into = now.minute * 60 + now.second + now.microsecond * 1e-6
    if into > 25.0:
        return False
    for _aid, out, _err in results or []:
        if not isinstance(out, dict):
            continue
        act = str(out.get("action") or "")
        if act in {"wait_freeze", "wait_shared_entry"}:
            return True
    return False


def sync_board_freeze_to_traders(
    traders: list[LiveBoardCrushTrader], board: dict[str, Any] | None
) -> str:
    """Install freeze from one shared board onto every account (no recompute).

    Returns installed kind (``1h`` / ``ticker`` / empty).
    Skips when board is sticky px-only (freeze already installed) — only fills
    accounts that are still missing this hour's freeze.
    """
    if not traders or not isinstance(board, dict):
        return ""
    rets = dict(board.get("rets") or {})
    if not rets:
        return ""
    cur_hk, _ = _bj_hour_open_ms()
    board_hk = _board_rank_hour_key(board) or ""
    # Never stamp previous-hour ranks onto accounts after :00.
    if board_hk and board_hk != cur_hk:
        log.warning(
            "shared freeze skip stale board hour=%s want=%s source=%s",
            board_hk,
            cur_hk,
            board.get("source"),
        )
        return ""
    if _board_is_final_1h(board) and not board_hk:
        log.warning("shared freeze skip 1h board missing hour_key")
        return ""
    hour_key = board_hk or cur_hk
    vols = dict(board.get("vols") or {})
    if _board_is_final_1h(board):
        kind = "1h"
    elif bool(board.get("rank_pending_1h")):
        kind = "ticker"
    else:
        kind = str(board.get("freeze_kind") or board.get("kind") or "ticker")
    open_px = {
        str(a): float(b)
        for a, b in dict(board.get("open_px") or {}).items()
        if float(b or 0) > 0
    }
    n_apply = 0
    for tr in traders:
        try:
            want = tr._want_freeze_kind()
            # Never push 1H entry freeze onto ticker-mode accounts (or vice versa).
            if kind == "1h" and want != "1h":
                continue
            if kind == "ticker" and want == "1h":
                pass
            elif kind not in ("1h", "ticker"):
                continue
            if tr._entry_freeze_ready(hour_key):
                continue
            if tr._rank_freeze_key and tr._rank_freeze_key != hour_key:
                tr._rank_freeze = None
                tr._rank_freeze_key = ""
                tr._rank_freeze_ticker = None
            # Memory copy from leader board — no per-account disk restore.
            ok = tr.install_freeze_memory(
                hour_key, kind=kind, rets=rets, vols=vols, px=open_px or None
            )
            if not ok:
                tr.apply_freeze_snapshot(
                    hour_key, kind=kind, rets=rets, vols=vols, px=open_px or None
                )
            n_apply += 1
        except Exception as e:
            log.warning(
                "shared freeze sync account=%s failed: %s",
                tr.cfg.account_id or "default",
                e,
            )
    if n_apply:
        log.info(
            "shared freeze synced kind=%s hour=%s n_rets=%d → %d accounts (memory)",
            kind,
            hour_key,
            len(rets),
            n_apply,
        )
    return kind if n_apply else ""


def parallel_tick_round(
    traders: list[LiveBoardCrushTrader],
    *,
    needers: list[LiveBoardCrushTrader],
    max_workers: int | None = None,
) -> list[tuple[str, dict[str, Any] | None, BaseException | None]]:
    """One tick per account. Snap/freeze **once**, broadcast, then tick all.

    Returns (account_id, out, err) in the same order as `traders`.
    """
    if not traders:
        return []
    workers = int(max_workers) if max_workers and max_workers > 0 else _default_tick_workers()
    workers = max(1, min(workers, len(traders)))

    # Hour just rolled but the caller planned the round in :59 (prior freeze
    # looked ready → empty needers). Force one shared snap for this hour.
    leader0 = traders[0]
    try:
        cur_hk0, _ = _bj_hour_open_ms()
    except Exception:
        cur_hk0 = ""
    if (
        cur_hk0
        and bool(getattr(leader0.cfg, "board_freeze_hour", False))
        and not leader0._entry_freeze_ready(cur_hk0)
        and not needers
    ):
        needers = list(traders)
        log.info(
            "shared board force needers=%d (hour freeze missing %s)",
            len(needers),
            cur_hk0,
        )
    needer_ids = {id(t) for t in needers}

    shared_board: dict[str, Any] | None = None
    prep_th: threading.Thread | None = None
    # Hour roll / freeze missing: snap once. Restart mid-hour: restore disk first
    # — never rebake a write-once freeze into memory from a fresh ticker pull.
    if needers:
        try:
            t_snap = time.time()
            leader = needers[0]
            cur_hk, _ = _bj_hour_open_ms()
            if bool(getattr(leader.cfg, "board_freeze_hour", False)):
                # Leader only: promote t59 preinstall / stage. Peers get the
                # freeze by memory sync after the board is ready — never serial
                # disk restore for all five accounts (:00 +24s regression).
                try:
                    if leader._try_restore_entry_freeze(cur_hk):
                        log.info(
                            "shared board restored freeze hour=%s n_rets=%d",
                            cur_hk,
                            len((leader._rank_freeze or {}).get("rets") or {}),
                        )
                except Exception as e:
                    log.warning(
                        "restore freeze account=%s: %s",
                        leader.cfg.account_id or "default",
                        e,
                    )
            freeze_on = bool(getattr(leader.cfg, "board_freeze_hour", False))
            force_hour_freeze = freeze_on and (not leader._entry_freeze_ready(cur_hk))
            # Hour-open freeze missing: wait for t59/h00 → thin preinstall.
            # User 2026-10-10: never full-snap (14s boundary < 28s snap).
            if force_hour_freeze:
                for tr in traders:
                    try:
                        tr.warm_major_flat_1m()
                    except Exception as e:
                        log.warning("major flat 1m warm: %s", e)
                if (
                    prep_th is None
                    and leader._bj01_entry_hour(datetime.now(BJ).hour)
                ):
                    def _hour_entry_prep(tr: LiveBoardCrushTrader = leader) -> None:
                        try:
                            nowp = datetime.now(BJ)
                            tr.prep_entry_peers(
                                nowp.replace(minute=0, second=0, microsecond=0)
                            )
                        except Exception as e:
                            log.warning("entry prep overlap: %s", e)

                    prep_th = threading.Thread(
                        target=_hour_entry_prep,
                        name="board-entry-prep-hour",
                        daemon=True,
                    )
                    prep_th.start()
                log.info(
                    "shared board wait preinstall hour=%s (no full snap)",
                    cur_hk,
                )
                leader.wait_boundary_preinstall_freeze(cur_hk, timeout_sec=180.0)
                force_hour_freeze = freeze_on and (
                    not leader._entry_freeze_ready(cur_hk)
                )
            shared_board = None
            if freeze_on and leader._entry_freeze_ready(cur_hk):
                if leader._bj01_wave_pending():
                    shared_board = leader._board_from_preinstall_fire()
                    if shared_board is not None:
                        log.info(
                            "shared board preinstall fire in %.3fs kind=%s n_rets=%d "
                            "source=%s (leader→memory sync)",
                            time.time() - t_snap,
                            (shared_board or {}).get("freeze_kind"),
                            len((shared_board or {}).get("rets") or {}),
                            (shared_board or {}).get("source"),
                        )
                if shared_board is None:
                    # Mid-hour / wave done: sticky freeze + px only.
                    shared_board = leader._board_from_sticky_freeze()
                    if shared_board is not None:
                        log.info(
                            "shared board sticky+px in %.2fs kind=%s n_rets=%d "
                            "(leader→memory sync)",
                            time.time() - t_snap,
                            (shared_board or {}).get("freeze_kind"),
                            len((shared_board or {}).get("rets") or {}),
                        )
            elif freeze_on and force_hour_freeze:
                log.warning(
                    "shared board freeze still missing hour=%s after wait — "
                    "skip full snap (wait next tick)",
                    cur_hk,
                )
            elif shared_board is None and not freeze_on:
                log.info(
                    "shared board snap start needers=%d",
                    len(needers),
                )
                shared_board = leader._snap_board()
                log.info(
                    "shared board snap done in %.1fs source=%s n_rets=%d pending_1h=%s",
                    time.time() - t_snap,
                    (shared_board or {}).get("source"),
                    len((shared_board or {}).get("rets") or {}),
                    bool((shared_board or {}).get("rank_pending_1h")),
                )
        except Exception as e:
            log.warning("shared board snap failed: %s — retry once (no hour-freeze snap)", e)
            try:
                leader = needers[0]
                cur_hk, _ = _bj_hour_open_ms()
                freeze_on = bool(getattr(leader.cfg, "board_freeze_hour", False))
                if freeze_on:
                    leader._try_restore_entry_freeze(cur_hk)
                    if not leader._entry_freeze_ready(cur_hk):
                        leader.wait_boundary_preinstall_freeze(
                            cur_hk, timeout_sec=180.0
                        )
                    shared_board = None
                    if leader._entry_freeze_ready(cur_hk):
                        if leader._bj01_wave_pending():
                            shared_board = leader._board_from_preinstall_fire()
                        if shared_board is None:
                            shared_board = leader._board_from_sticky_freeze()
                else:
                    shared_board = leader._snap_board()
            except Exception as e2:
                log.warning("shared board snap retry failed: %s", e2)
                shared_board = None

        if shared_board is not None:
            synced = sync_board_freeze_to_traders(traders, shared_board)
            # Stale cross-hour snap: do not feed previous-hour ranks into ticks.
            board_hk = _board_rank_hour_key(shared_board) or ""
            cur_hk, _ = _bj_hour_open_ms()
            if board_hk and board_hk != cur_hk:
                log.warning(
                    "shared board discarded stale hour=%s want=%s (synced=%s)",
                    board_hk,
                    cur_hk,
                    synced or "-",
                )
                shared_board = None
            elif bool((shared_board or {}).get("rank_pending_1h")):
                try:
                    from okxuai.live_board_crush import (
                        _1h_rank_usable,
                        _board_wait_new_1h_bar,
                    )

                    _, hour_ts = _bj_hour_open_ms()
                    if not _board_wait_new_1h_bar():
                        got = traders[0]._rank_open_nh_1h_at(hour_ts)
                        if _1h_rank_usable(got):
                            shared_board = traders[0]._snap_board()
                            sync_board_freeze_to_traders(traders, shared_board)
                            log.info(
                                "shared board 1H at-hour n_ok=%s pending=%s",
                                (shared_board or {}).get("rank_meta", {}).get("n_ok")
                                if isinstance((shared_board or {}).get("rank_meta"), dict)
                                else (got or {}).get("n_ok"),
                                bool((shared_board or {}).get("rank_pending_1h")),
                            )
                        else:
                            traders[0]._rank_open_nh_1h_ensure_bg(hour_ts)
                            traders[0]._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                    else:
                        traders[0]._rank_open_nh_1h_ensure_bg(hour_ts)
                        traders[0]._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                except Exception as e:
                    log.warning("shared 1H hour bake failed: %s", e)

    # If shared snap still missing, serialize ticks; first needer snaps once under lock.
    if needers and shared_board is None:
        workers = 1

    def _board_copy(src: dict[str, Any] | None) -> dict[str, Any] | None:
        if not src:
            return None
        out = dict(src)
        for k in ("rets", "vols", "px", "rank_meta"):
            if isinstance(src.get(k), dict):
                out[k] = dict(src[k])
        return out

    _fb_lock = threading.Lock()

    if prep_th is not None:
        prep_th.join(timeout=20.0)

    shared_entry: dict[str, Any] | None = None
    if len(traders) > 1 and shared_board is not None:
        # Prefer a non-invert (D) account as plan leader. Invert peers flip at consume.
        leader = next(
            (
                tr
                for tr in traders
                if not bool(getattr(tr.cfg, "bj01_invert_entry", False))
            ),
            traders[0],
        )
        try:
            now_plan = datetime.now(BJ)
            if leader._bj01_rev_on() and leader._bj01_entry_hour(int(now_plan.hour)):
                day_key = now_plan.strftime("%Y-%m-%d")
                wave_key = f"{day_key}:{int(now_plan.hour)}"
                need_plan = False
                for tr in traders:
                    if wave_key not in set(tr.state.bj01_waves_done or []):
                        need_plan = True
                        break
                bj_board = leader._bj01_entry_board(shared_board) if need_plan else None
                if bj_board is not None:
                    # Prefer names already packed; do not wait out div_entry HTTP.
                    try:
                        board_hts = int(shared_board.get("hour_ts") or 0)
                    except Exception:
                        board_hts = 0
                    if board_hts <= 0:
                        try:
                            board_hts = int(_bj_hour_open_ms()[1])
                        except Exception:
                            board_hts = 0
                    if isinstance(bj_board, dict) and not int(bj_board.get("hour_ts") or 0):
                        bj_board = dict(bj_board)
                        bj_board["hour_ts"] = board_hts
                    # Wait for first div (earlier K) or t59 thin pack — not stage_pre.
                    t_wait = time.time()
                    while time.time() - t_wait < 5.0:
                        first_ok = False
                        try:
                            first_ok = bool(
                                leader._first_div_entry_ready(int(board_hts))
                            )
                        except Exception:
                            first_ok = False
                        pre = getattr(leader, "_thin_pre", None)
                        src = (
                            str(pre.get("src") or "")
                            if isinstance(pre, dict)
                            else ""
                        )
                        if first_ok:
                            break
                        if (
                            isinstance(pre, dict)
                            and int(pre.get("hour_ts") or 0) == int(board_hts)
                            and src in {"t59", "h00"}
                            and bool(pre.get("div_entry_pre"))
                            and (pre.get("jobs") is not None)
                        ):
                            break
                        thin_run = bool(getattr(leader, "_thin_pre_running", False))
                        div_run = bool(getattr(leader, "_thin_div_running", False))
                        if not thin_run and not div_run and (time.time() - t_wait) > 0.8:
                            break
                        time.sleep(0.02)
                    # t59 freeze names (never reuse stage_pre jobs).
                    jobs, skip = leader._bj01_build_pick_jobs(
                        bj_board, account_blind=True
                    )
                    jobs = leader._shared_entry_jobs(jobs)
                    div_pre = False
                    # Always: t59 names × first div (earlier K). Fallback HTTP once.
                    reused = None
                    try:
                        reused = leader._apply_first_div_entry_jobs(
                            jobs, int(board_hts)
                        )
                    except Exception as e:
                        log.warning("shared entry apply_first_div: %s", e)
                    if reused is not None:
                        jobs, dskip = reused
                        div_pre = True
                        if not jobs and not skip:
                            skip = "bj01_div_entry_empty"
                        log.info(
                            "shared entry div_entry reuse_first hour_ts=%s "
                            "skip=%d kept=%d",
                            board_hts,
                            len(dskip or []),
                            sum(len(sp) for _s, _c, sp in (jobs or [])),
                        )
                    elif jobs:
                        try:
                            j2, dskip = leader._div_entry_filter_jobs(
                                [
                                    (str(s), int(c), list(sp or []))
                                    for s, c, sp in jobs
                                ],
                                asof_ms=int(board_hts),
                                skip_loose=leader._div_entry_ignore_loose(
                                    int(board_hts)
                                ),
                            )
                            jobs = [
                                (
                                    str(s),
                                    int(c),
                                    [(str(a), float(b), float(d)) for a, b, d in sp],
                                )
                                for s, c, sp in j2
                            ]
                            if not jobs and not skip:
                                skip = "bj01_div_entry_empty"
                            div_pre = True
                            log.info(
                                "shared entry div_entry leader-once hour_ts=%s "
                                "skip=%d kept=%d (no first pack)",
                                board_hts,
                                len(dskip or []),
                                sum(len(sp) for _s, _c, sp in jobs),
                            )
                        except Exception as e:
                            log.warning("shared entry div_entry leader-once: %s", e)
                    try:
                        leader._blag_build_from_boundary(int(board_hts))
                        # Shared jobs are still D-sided; invert peers flip later.
                        jobs = leader._blag_filter_pick_jobs(
                            jobs, d_sided_plan=True
                        )
                    except Exception as e:
                        log.warning("shared entry blag: %s", e)
                    if not jobs and not skip:
                        skip = "bj01_empty"
                    # No fire Barrier — each account sends when ready (用户: 5号就绪不用等).
                    shared_entry = {
                        "jobs": jobs,
                        "skip": skip,
                        "div_entry_pre": div_pre,
                    }
                    # t59 blag/thin live on the leader only; copy so peers skip live 1m.
                    n_maps = 0
                    for tr in traders:
                        try:
                            tr.adopt_leader_entry_maps(leader)
                            n_maps += 1
                        except Exception as e:
                            log.warning(
                                "adopt entry maps account=%s: %s",
                                tr.cfg.account_id or "default",
                                e,
                            )
                    n_picks = sum(len(sp) for _s, _c, sp in jobs)
                    log.info(
                        "shared entry plan leader=%s picks=%d skip=%s "
                        "maps→%d accounts (no fire barrier)",
                        leader.cfg.account_id or "default",
                        n_picks,
                        skip or "-",
                        n_maps,
                    )
        except Exception as e:
            log.warning("shared entry plan failed: %s — each account computes", e)
            shared_entry = None

    def _run(tr: LiveBoardCrushTrader) -> dict[str, Any]:
        nonlocal shared_board
        board: dict[str, Any] | None = None
        if shared_board is not None:
            # Same snap for every account (freeze already broadcast).
            board = _board_copy(shared_board)
        elif id(tr) in needer_ids:
            # Fallback: only one account builds; then broadcast to all.
            # Hour-freeze books must not full-snap here (wait preinstall only).
            with _fb_lock:
                if shared_board is None:
                    if bool(getattr(tr.cfg, "board_freeze_hour", False)):
                        try:
                            hk_fb, _ = _bj_hour_open_ms()
                            tr.wait_boundary_preinstall_freeze(
                                hk_fb, timeout_sec=60.0
                            )
                            if tr._bj01_wave_pending():
                                shared_board = tr._board_from_preinstall_fire()
                            if shared_board is None:
                                shared_board = tr._board_from_sticky_freeze()
                        except Exception as e:
                            log.warning("fallback wait preinstall: %s", e)
                    else:
                        shared_board = tr._snap_board()
                    if shared_board is not None:
                        sync_board_freeze_to_traders(traders, shared_board)
                board = _board_copy(shared_board)
        try:
            return tr.tick(board=board, shared_entry=shared_entry)
        finally:
            tr.release_shared_fire()

    results: list[tuple[str, dict[str, Any] | None, BaseException | None]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run, tr) for tr in traders]
        for tr, fut in zip(traders, futs):
            aid = tr.cfg.account_id or "default"
            try:
                out = fut.result()
                results.append((aid, out, None))
            except BaseException as e:
                log.exception("tick account=%s: %s", aid, e)
                try:
                    tr._run_after_order()
                except Exception:
                    pass
                try:
                    tr.state.last_error = str(e)[:200]
                    tr._save_state()
                except Exception:
                    pass
                results.append((aid, None, e))
    return results


def _assert_no_single_live(root: Path) -> None:
    """Deprecated: use acquire_board_live_lock (kept for callers/tests)."""
    from okxuai.lockfile import BOARD_LIVE_LEGACY_LOCK_NAME

    single = root / "runs" / BOARD_LIVE_LEGACY_LOCK_NAME
    if ProcessLock.is_held(single):
        raise SystemExit(
            f"检测到单账号实盘仍在跑（{single}）。"
            "请先停掉旧进程，再开实盘，避免同一 API 双开。"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description="OKXUAI multi-account board crush (one process)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--skip-preflight", action="store_true")
    ap.add_argument(
        "--accounts-dir",
        default="",
        help="默认 <app>/accounts",
    )
    ap.add_argument("--poll", type=float, default=None, help="覆盖各账号 poll_sec")
    ap.add_argument(
        "--workers",
        type=int,
        default=None,
        help=f"并行 tick 线程数（默认 min({_DEFAULT_MAX_WORKERS}, 账号数)）",
    )
    # Ignore launcher flags when invoked via OKXUAI.exe --live-board-multi
    args, _unknown = ap.parse_known_args()

    root = app_root()
    accounts_dir = Path(args.accounts_dir) if args.accounts_dir else root / "accounts"
    (root / "runs").mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_board_multi.log", encoding="utf-8"),
        ],
    )

    found = discover_account_envs(accounts_dir)
    if not found:
        raise SystemExit(
            f"未找到账号。请放 {accounts_dir}\\acc1.env … 或配置根目录 .env"
        )
    assert_unique_account_state_dirs([aid for aid, _ in found])

    lock = None
    if args.no_lock and not args.dry_run:
        log.warning(
            "--no-lock: 进程锁已禁用，同一 API Key 可能双开下单。仅调试时使用。"
        )
    if not args.no_lock and not args.dry_run:
        lock = acquire_board_live_lock(root)
        log.info("multi lock acquired pid=%s once=%s", os.getpid(), args.once)

    traders: list[LiveBoardCrushTrader] = []
    try:
        for account_id, env_path in found:
            tr = build_trader(account_id, env_path, dry=bool(args.dry_run))
            if args.poll is not None:
                tr.cfg.poll_sec = float(args.poll)
            account_runs_dir(account_id)  # ensure dir
            if not args.skip_preflight and not args.dry_run:
                checks = tr.preflight()
                eq_row = next((c for c in checks if c.get("name") == "equity"), None)
                if eq_row and not eq_row.get("ok"):
                    # <50U: skip this account only; do not abort the whole process.
                    log.warning(
                        "[%s] equity < 50U (%.4f), skip account — others continue",
                        account_id,
                        float(eq_row.get("detail") or 0),
                    )
                    continue
                block = tr.preflight_failed(checks)
                if block:
                    raise SystemExit(f"[{account_id}] preflight: {block}")
            traders.append(tr)
            log.info(
                "loaded account=%s env=%s state=%s lever=%s margin=%s",
                account_id or "default",
                env_path.name,
                tr._state_path(),
                tr.cfg.lever,
                tr.cfg.max_margin_usdt,
            )

        if not traders:
            raise SystemExit("无可用账号（全部因权益<50U 被跳过或未通过 preflight）")

        if not args.dry_run:
            assert_unique_api_keys(traders)

        log.info("multi-account start n=%d dry=%s", len(traders), args.dry_run)

        want_1h = bool(getattr(traders[0].cfg, "board_rank_1h", False))
        want_kind = traders[0]._want_freeze_kind()

        # Startup: fill last 24 closed 1H bars only when entry freeze uses 1H open24.
        if want_1h:
            log.info("BOARD 1H history ensure (need last 24 closed bars)…")
            er = traders[0].ensure_1h_history_for_board(need_bars=24)
            log.info(
                "BOARD 1H history ensure summary ok=%s/%s filled=%s fail=%s sec=%s",
                er.get("ok_n"),
                er.get("n"),
                er.get("filled_n"),
                er.get("fail_n"),
                er.get("sec"),
            )

        # Startup: wait for hour freeze before arming new entries (manage-only until then).
        for tr in traders:
            tr._entries_armed = False
        log.info(
            "BOARD warmup: waiting for %s freeze before new entries…",
            want_kind,
        )
        wr = traders[0].warmup_entry_freeze(
            stop_flag=lambda: False,
            arm=False,
        )
        fr = traders[0]._rank_freeze or {}
        hk = traders[0]._rank_freeze_key
        if (
            not wr.get("ok")
            or not fr.get("rets")
            or not hk
            or str(fr.get("kind") or "") != want_kind
        ):
            raise SystemExit(
                f"{want_kind}冻榜未就绪，拒绝开仓: wr={wr} kind={fr.get('kind')} "
                f"n_rets={len(fr.get('rets') or {})}"
            )
        for tr in traders:
            tr.apply_freeze_snapshot(
                hk,
                kind=str(fr.get("kind") or wr.get("kind") or ""),
                rets=dict(fr.get("rets") or {}),
                vols=dict(fr.get("vols") or {}),
            )
            tr._entries_armed = True
        log.info(
            "BOARD warmup done kind=%s n=%s sec=%s timeout=%s prev_ok=%s",
            wr.get("kind"),
            wr.get("n_rets"),
            wr.get("sec"),
            wr.get("timeout"),
            wr.get("prev_ok"),
        )

        # Cold-start displace: prefer prior-hour sticky freeze (ticker disk / 1H).
        # Never block minute-scale on a full 1H rebuild when ticker cache exists.
        if bool(getattr(traders[0].cfg, "board_displace_filter", False)):
            try:
                from okxuai.live_board_crush import (
                    HOUR_MS,
                    _bj_hour_key_from_ts,
                    _bj_hour_open_ms,
                    _load_entry_freeze_disk,
                )

                _, hour_ts = _bj_hour_open_ms()
                prev_ts = int(hour_ts) - HOUR_MS
                prev_key = _bj_hour_key_from_ts(prev_ts)
                built = None
                kind_prev = "1h_proxy"
                if not want_1h:
                    hit = _load_entry_freeze_disk(prev_key, "ticker")
                    if hit and hit.get("rets"):
                        built = hit
                        kind_prev = "ticker"
                        log.info(
                            "BOARD displace warmup: prev-hour ticker freeze %s n=%s",
                            prev_key,
                            len(hit.get("rets") or {}),
                        )
                if built is None:
                    log.info("BOARD displace warmup: prev-hour 1H @ %s…", prev_ts)
                    built = traders[0]._rank_open_nh_1h_at(prev_ts)
                    kind_prev = "1h" if want_1h else "1h_proxy"
                n_prev = len((built or {}).get("rets") or {})
                if n_prev:
                    meta = traders[0]._board_snap_meta(
                        {
                            "rets": dict((built or {}).get("rets") or {}),
                            "vols": dict((built or {}).get("vols") or {}),
                        },
                        long_board=False,
                    )
                    meta["kind"] = kind_prev
                    for tr in traders:
                        tr._board_prev_hour = dict(meta)
                    log.info(
                        "BOARD displace warmup ok kind=%s n_rets=%s",
                        meta["kind"],
                        n_prev,
                    )
                else:
                    log.warning("BOARD displace warmup: empty prev — displace deferred")
            except Exception as e:
                log.warning("BOARD displace warmup failed: %s", e)

        if args.once:
            now = datetime.now(BJ)
            needers = [tr for tr in traders if _may_need_entry_board(tr, now)]
            for aid, out, err in parallel_tick_round(
                traders, needers=needers, max_workers=args.workers
            ):
                if err is not None:
                    print({"account": aid, "error": str(err)})
                else:
                    print(
                        {
                            "account": aid,
                            "action": (out or {}).get("action"),
                            "equity": (out or {}).get("equity"),
                            "open_legs": (out or {}).get("open_legs"),
                        }
                    )
            return 0

        stop = {"flag": False}
        if want_1h:
            # Every account must see the peer list. Tick wait_shared_entry only
            # when len(peers)>1; leader-only peers made followers solo-pick,
            # skip, and mark the wave done when freeze arrived late.
            peer_list = list(traders)
            for tr in traders:
                tr._entry_prep_peers = peer_list
            traders[0].start_1h_board_prewarm(stop_flag=lambda: bool(stop["flag"]))

        def _sig(signum, _f):  # noqa: ANN001
            log.warning("signal %s", signum)
            stop["flag"] = True
            if want_1h:
                try:
                    traders[0].stop_1h_board_prewarm()
                except Exception:
                    pass

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _sig)
            except Exception:
                pass

        poll = max(5.0, min(float(t.cfg.poll_sec) for t in traders))
        tick_w = args.workers if args.workers and args.workers > 0 else _default_tick_workers()
        log.info(
            "parallel ticks workers=%s n_accounts=%s",
            min(tick_w, len(traders)),
            len(traders),
        )
        while not stop["flag"]:
            t0 = time.time()
            sleep_if_near_hour_boundary(
                guard_sec=8.0,
                pad_sec=0.05,
                stop_flag=lambda: bool(stop["flag"]),
            )
            if stop["flag"]:
                break
            now = datetime.now(BJ)
            if want_1h:
                try:
                    traders[0].ensure_next_hour_board_stage()
                except Exception as e:
                    log.warning("hour board stage: %s", e)
            needers = [tr for tr in traders if _may_need_entry_board(tr, now)]
            round_out: list[tuple[str, dict[str, Any] | None, BaseException | None]] = []
            for aid, out, err in parallel_tick_round(
                traders, needers=needers, max_workers=args.workers
            ):
                round_out.append((aid, out, err))
                if stop["flag"]:
                    break
                if err is not None:
                    continue
                log.info(
                    "tick account=%s action=%s session=%s open=%s eq=%s",
                    aid,
                    (out or {}).get("action"),
                    (out or {}).get("session"),
                    (out or {}).get("open_legs"),
                    (out or {}).get("equity"),
                )
            if retry_immediately_for_hour_freeze(round_out, now=now):
                log.info("hour-open freeze not ready — retry tick now (skip 30s poll)")
                time.sleep(0.05)
                continue
            elapsed = time.time() - t0
            sleep_for_poll(
                poll,
                elapsed,
                stop_flag=lambda: bool(stop["flag"]),
            )
        if want_1h:
            try:
                traders[0].stop_1h_board_prewarm()
            except Exception:
                pass
        return 0
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
