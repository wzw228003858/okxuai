"""Runtime resource caps for tiny VPS (e.g. 2 vCPU / 2GB / HDD).

Env overrides:
  OKXUAI_LOW_SPEC=1|0   force on/off
  OKXUAI_RANK_WORKERS=N override 1H board thread count
  BOARD_1H_PREWARM_WORKERS=N override background tip loop threads
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache

log = logging.getLogger("okxuai.runtime")


def _env_bool(name: str) -> bool | None:
    raw = (os.getenv(name) or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


@lru_cache(maxsize=1)
def is_low_spec() -> bool:
    forced = _env_bool("OKXUAI_LOW_SPEC")
    if forced is not None:
        return forced
    cpu = int(os.cpu_count() or 2)
    # 1–2 vCPU cloud boxes (common cheap CN VPS) — treat as low-spec.
    if cpu <= 2:
        return True
    # Optional: very small RAM if psutil available
    try:
        import psutil  # type: ignore

        total_gb = float(psutil.virtual_memory().total) / (1024.0**3)
        if total_gb > 0 and total_gb <= 2.5 and cpu <= 4:
            return True
    except Exception:
        pass
    return False


def rank_max_workers() -> int:
    """Thread count for full-market 1H open24 tip/disk scan (I/O-bound).

    Override: OKXUAI_RANK_WORKERS=N (1–32).
    Default: 4 on low-spec; else min(16, max(8, cpu_count)).
    """
    raw = (os.getenv("OKXUAI_RANK_WORKERS") or "").strip()
    if raw:
        try:
            return max(1, min(32, int(float(raw))))
        except Exception:
            pass
    if is_low_spec():
        return 4
    cpu = int(os.cpu_count() or 4)
    # Hour-open freeze is HTTP-bound; more threads cut wall time hard on desktop/server.
    return max(8, min(16, cpu))


def prewarm_max_workers() -> int:
    """Background tip loop — keep modest so live ticks are not starved.

    Default 1 on low-spec, 2 otherwise. Override: BOARD_1H_PREWARM_WORKERS.
    """
    raw = (
        os.getenv("BOARD_1H_PREWARM_WORKERS")
        or os.getenv("OKXUAI_BOARD_1H_PREWARM_WORKERS")
        or ""
    ).strip()
    if raw:
        try:
            return max(1, min(8, int(float(raw))))
        except Exception:
            pass
    return 1 if is_low_spec() else 2


def chart_board_interval_sec() -> float:
    return 60.0 if is_low_spec() else 15.0


def chart_candle_interval_sec() -> float:
    return 20.0 if is_low_spec() else 5.0


def chart_board_refresh_age_sec() -> float:
    return 45.0 if is_low_spec() else 12.0


def chart_use_ticker_board() -> bool:
    """Chart UI on low-spec: ticker board only (live process owns 1H rank)."""
    forced = _env_bool("OKXUAI_CHART_TICKER_BOARD")
    if forced is not None:
        return forced
    return is_low_spec()


def open_browser_on_chart_start() -> bool:
    forced = _env_bool("OKXUAI_OPEN_BROWSER")
    if forced is not None:
        return forced
    # Chrome on 2GB VPS often OOMs / freezes the box.
    return not is_low_spec()


def live_account_tick_workers(n_accounts: int) -> int:
    """Multi-account tick concurrency — never force 1 on low-spec."""
    return max(1, min(8, int(n_accounts)))


def log_runtime_profile(prefix: str = "runtime") -> None:
    cpu = int(os.cpu_count() or 0)
    log.info(
        "%s low_spec=%s cpu=%s rank_workers=%s prewarm_workers=%s chart_ticker=%s open_browser=%s",
        prefix,
        is_low_spec(),
        cpu,
        rank_max_workers(),
        prewarm_max_workers(),
        chart_use_ticker_board(),
        open_browser_on_chart_start(),
    )
