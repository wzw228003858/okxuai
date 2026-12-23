"""Live BJ board crush (flip05 trail).

Default pack ``recommend_F_flip05_trail.json``: day_flow flip_long_up (prior BJ-day
BTC > thr → long gainers; else short losers), 1H open/open-Nh rank (Nh=6), no fixed
TP, trail arm/gap + hard SL, anytime max_slots, compound equity*0.95/n.
Filters: dispersion / vol / abs-ret / deny / funding / cool / major reclaim.
Exit: trail SL amend / hard SL / max-hold / BJ open flat_all / major_up flat shorts.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .client import OkxClient
from .history import (
    ensure_candles,
    ensure_universe_recent_1h,
    fetch_history_candles,
    fetch_tip_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
    recent_1h_closed_coverage,
    bj_hour_floor_ms,
)
from .live_board_regime import (
    btc_prior_day_ret,
    build_bj_daily_closes,
    day_flow_side_jobs,
    dir_side_jobs,
    majors_composite_ret,
    majors_thr_long,
    majors_thr_short,
    passes_board_displace,
    raw_board_top_n,
    trend_regime_at,
)
from .paths import app_root

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


def _trail_bar_touched(
    side: str, o: float, h: float, l: float, floor_px: float | None
) -> bool:
    """Closed 1s bar vs the floor from the previous bar (BT same-bar arm waits)."""
    px = float(floor_px or 0.0)
    if px <= 0 or o <= 0:
        return False
    if str(side or "").lower() == "long":
        return o <= px + 1e-12 or l <= px + 1e-12
    return o >= px - 1e-12 or h >= px - 1e-12


def _1h_rows_keep_recent(
    rows: list[list[str]], *, need_ts: int | None = None
) -> list[list[str]]:
    """Board freeze only needs ~1D trailing vol + Nh lookback, not the full file."""
    if not rows:
        return rows
    cut = 0
    if need_ts is not None:
        try:
            cut = int(need_ts) - 36 * HOUR_MS
        except Exception:
            cut = 0
    if cut <= 0:
        return rows
    out: list[list[str]] = []
    for r in rows:
        try:
            if int(float(r[0])) >= cut:
                out.append(r)
        except Exception:
            continue
    return out or rows

# --- Explicit OFF / fallback knobs (do not treat 0 as “missing”) ---
# Fixed take-profit OFF. Wins exit via trail_arm/trail_gap (+ hard SL).
NO_FIXED_TP_PCT = 0.0
# max_hold_sec == 0 ⇒ time-flat DISABLED (hold until TP/SL/trail/other).
MAX_HOLD_OFF_SEC = 0.0
# Only when recommend omits both max_hold_sec and max_hold_h (A/C set 0 explicitly).
LIVE_MAX_HOLD_DEFAULT_H = 18.0
LIVE_MAX_HOLD_DEFAULT_SEC = LIVE_MAX_HOLD_DEFAULT_H * 3600.0
# Ghost-leg GC floor when time-flat is OFF (not a trading max-hold).
GHOST_AGE_FLOOR_SEC = 36.0 * 3600.0

# Process-wide 1H open-Nh rank cache (multi-account parallel snaps share one build/hour)
_OPEN_NH_1H_LOCK = threading.Lock()
_OPEN_NH_1H_CACHE: dict[str, dict[str, Any]] = {}
_OPEN_NH_1H_BUILDING: dict[str, threading.Event] = {}
_OPEN_NH_1H_KICKED: set[str] = set()


def _bj_hour_key_from_ts(hour_ts: int) -> str:
    return datetime.fromtimestamp(int(hour_ts) / 1000.0, tz=BJ).strftime("%Y-%m-%dT%H")


def _board_is_final_1h(board: dict[str, Any] | None) -> bool:
    """True when board rets are BT-parity 1H open-Nh (not ticker provisional)."""
    if not board:
        return False
    if board.get("rank_pending_1h"):
        return False
    src = str(board.get("source") or "")
    return src.startswith("1h_open_nh") or src.startswith("1h_open24")


def _board_rank_hour_key(board: dict[str, Any] | None) -> str:
    """Hour key stamped on a snap/rank, if any."""
    if not board:
        return ""
    meta = board.get("rank_meta")
    if isinstance(meta, dict) and meta.get("hour_key"):
        return str(meta.get("hour_key") or "")
    if board.get("hour_key"):
        return str(board.get("hour_key") or "")
    return ""


def _board_1h_block_wait() -> bool:
    """If set, snap waits for 1H (old behaviour). Default: ticker first, upgrade later."""
    raw = (os.getenv("BOARD_1H_BLOCK") or os.getenv("OKXUAI_BOARD_1H_BLOCK") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _1h_rank_min_ok() -> int:
    """Floor for a usable 1H board. Env ``BOARD_1H_MIN_OK`` overrides.

    Was hard-coded 30. With D ``min_vol=20M``, weekend ``o_nh`` often sits
    26–35; a rigid 30 made one quiet hour look like "no stage" and the process
    spun wait_preinstall while later hours with the same quiet pool stayed dead.
    12 matches thin's small-pool floor (``max(8, n_cap*3)``) with headroom — still
    rejects empty/broken boards, but a 29-name hour can freeze and the next hour
    is independent again when density returns.
    """
    raw = (os.getenv("BOARD_1H_MIN_OK") or os.getenv("OKXUAI_BOARD_1H_MIN_OK") or "").strip()
    if raw:
        try:
            return max(1, int(float(raw)))
        except Exception:
            pass
    return 12


def _1h_rank_usable(built: dict[str, Any] | None, *, min_ok: int | None = None) -> bool:
    """Reject empty/sparse 1H builds so we do not freeze a broken board for the hour."""
    if not built:
        return False
    floor = _1h_rank_min_ok() if min_ok is None else max(1, int(min_ok))
    n_ok = int(built.get("n_ok") or len(built.get("rets") or {}) or 0)
    return n_ok >= floor


def _board_wait_new_1h_bar() -> bool:
    """Old hour-open path: HTTP until the new 1H row exists. Default off."""
    raw = (
        os.getenv("BOARD_1H_WAIT_NEW") or os.getenv("OKXUAI_BOARD_1H_WAIT_NEW") or ""
    ).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def board_stage_pre_sec() -> float:
    """Seconds before hour-open to start local 1H scan. Override BOARD_1H_STAGE_SEC.

    Default 260 (T−4m20s). 12:00 miss treated as network, not lead. Cap 300
    so env cannot re-open the old 480/PONS gap.
    """
    raw = (
        os.getenv("BOARD_1H_STAGE_SEC") or os.getenv("OKXUAI_BOARD_1H_STAGE_SEC") or ""
    ).strip()
    if raw:
        try:
            return max(15.0, min(300.0, float(raw)))
        except Exception:
            pass
    return 260.0


def board_thin_preload_sec() -> float:
    """Seconds before hour-open to start thin 1h + div tip prime.

    Default 370 (T−6m10s). 12:00 warm overrun treated as network, not lead.
    Override ``BOARD_THIN_PRELOAD_SEC``. Cap 1200.
    """
    raw = (
        os.getenv("BOARD_THIN_PRELOAD_SEC")
        or os.getenv("OKXUAI_BOARD_THIN_PRELOAD_SEC")
        or ""
    ).strip()
    if raw:
        try:
            return max(120.0, min(1200.0, float(raw)))
        except Exception:
            pass
    return 370.0


def board_div_entry_lead_sec() -> float:
    """Seconds before t59 to start first div_entry_pre.

    First div only needs to finish before t59 names (then apply_first).
    Default 50 = hist max filter ~30s (sync 29.6s) + 20s risk margin.
    Override ``BOARD_DIV_ENTRY_LEAD_SEC``. Cap 120 (full-pool warm is early prime).
    """
    raw = (
        os.getenv("BOARD_DIV_ENTRY_LEAD_SEC")
        or os.getenv("OKXUAI_BOARD_DIV_ENTRY_LEAD_SEC")
        or ""
    ).strip()
    if raw:
        try:
            return max(10.0, min(120.0, float(raw)))
        except Exception:
            pass
    return 50.0


def _freeze_rets_sig(rets: dict[str, Any] | None) -> tuple:
    """Board identity for thin_pre: inst set + rounded open-Nh rets (not names only)."""
    out: list[tuple[str, float]] = []
    for k, v in dict(rets or {}).items():
        try:
            out.append((str(k), round(float(v), 6)))
        except Exception:
            continue
    out.sort(key=lambda x: x[0])
    return tuple(out)


def _hour_stage_complete(hit: dict[str, Any] | None) -> bool:
    """Freeze only after the full-universe local 1H pass finished."""
    if not isinstance(hit, dict):
        return False
    n_scan = int(hit.get("n_scan") or 0)
    n_got = int(hit.get("n_got") or 0)
    if n_scan <= 0 or n_got < n_scan:
        return False
    return bool(hit.get("complete"))


_HOUR_STAGE_LOCK = threading.Lock()
_HOUR_STAGE: dict[str, Any] = {}
_HOUR_STAGE_BUILDING: set[str] = set()
_HOUR_1H_TIP_LOCK = threading.Lock()


def _hour_open_from_1h(
    by_ts: dict[int, list[str]],
    hour_ts: int,
    *,
    ticker_last: float | None = None,
    pre_hour_last: float | None = None,
    prefer_pre: bool = False,
    pre_src: str = "t59",
) -> tuple[float | None, str]:
    """open(H) for freeze.

    New 1H open if that row is already on disk. Otherwise the first on-time
    ticker: HH:59:59 (``t59``) or the hour itself (``h00``). A ticker pulled
    after that second is not used.
    """
    hour_ts = int(hour_ts)
    row = by_ts.get(hour_ts)
    if row:
        try:
            o = float(row[1])
            if o > 0:
                return o, "1h_open"
        except Exception:
            pass
    try:
        pre = float(pre_hour_last or 0)
    except Exception:
        pre = 0.0
    if pre > 0:
        return pre, str(pre_src or "t59")
    if prefer_pre:
        prev = by_ts.get(hour_ts - HOUR_MS)
        if prev:
            try:
                c = float(prev[4])
                if c > 0:
                    return c, "prev_close"
            except Exception:
                pass
        return None, ""
    try:
        last = float(ticker_last or 0)
    except Exception:
        last = 0.0
    if last > 0:
        return last, "ticker_last"
    prev = by_ts.get(hour_ts - HOUR_MS)
    if prev:
        try:
            c = float(prev[4])
            if c > 0:
                return c, "prev_close"
        except Exception:
            pass
    return None, ""


def _1h_rank_disk_path(hour_key: str) -> Path:
    safe = str(hour_key or "").replace(":", "").replace("/", "-")
    return _runs() / "board_1h_cache" / f"{safe}.json"


def _find_1h_rank_disk(hour_key: str) -> Path | None:
    """Resolve 1H rank file; plain BJ hour also matches ``{hour}_r{N}.json`` (board_rank_h).

    Prefers the file with the richest ``px`` map so a sparse plain-hour poison
    cannot shadow ``{hour}_r6.json``.
    """
    base = str(hour_key or "").strip()
    if not base:
        return None
    parent = _runs() / "board_1h_cache"
    if not parent.is_dir():
        return None
    safe = base.replace(":", "").replace("/", "-")
    candidates: list[Path] = []
    primary = parent / f"{safe}.json"
    if primary.exists():
        candidates.append(primary)
    # Exact rank-h key, or plain hour → all ``_r*`` siblings.
    if "_r" in safe.split("T")[-1]:
        p = parent / f"{safe}.json"
        if p.exists() and p not in candidates:
            candidates.append(p)
    else:
        candidates.extend(sorted(parent.glob(f"{safe}_r*.json")))
    best: Path | None = None
    best_score = (-1, -1)  # (n_px, n_ok)
    for p in candidates:
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            n_px = len(raw.get("px") or {})
            n_ok = int(raw.get("n_ok") or len(raw.get("rets") or {}) or 0)
            score = (n_px, n_ok)
            if score > best_score:
                best_score = score
                best = p
        except Exception:
            continue
    return best


def _1h_build_xlock_path(hour_key: str) -> Path:
    """Cross-process singleflight so A/C do not each tip-scan 474 swaps."""
    p = _1h_rank_disk_path(hour_key)
    return p.parent / f"{p.stem}.build.lock"


class _1hBuildXLock:
    """Non-blocking try / release for hour-rank HTTP build (A↔C share)."""

    def __init__(self, hour_key: str) -> None:
        self.path = _1h_build_xlock_path(hour_key)
        self._fh: Any = None

    def try_acquire(self) -> bool:
        if self._fh is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "a+", encoding="utf-8")
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh = fh
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(f"pid={os.getpid()} ts={time.time():.0f}\n")
                fh.flush()
            except Exception:
                pass
            return True
        except OSError:
            try:
                fh.close()
            except OSError:
                pass
            return False

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


def _wait_peer_1h_rank_or_xlock(
    hour_key: str, *, timeout_sec: float = 420.0
) -> tuple[dict[str, Any] | None, _1hBuildXLock | None]:
    """Wait for peer disk rank or acquire cross-process build lock.

    Returns ``(disk_hit, xlock)``. Caller builds only when ``xlock`` is set.
    """
    deadline = time.time() + max(30.0, float(timeout_sec))
    xlock = _1hBuildXLock(hour_key)
    last_log = 0.0
    while time.time() < deadline:
        disk = _load_1h_rank_disk(hour_key)
        if disk is not None and _1h_rank_usable(disk):
            return disk, None
        if xlock.try_acquire():
            disk = _load_1h_rank_disk(hour_key)
            if disk is not None and _1h_rank_usable(disk):
                xlock.release()
                return disk, None
            return None, xlock
        now = time.time()
        if now - last_log >= 30.0:
            last_log = now
            log.info(
                "BOARD 1H open-Nh wait peer hour=%s left=%.0fs",
                hour_key,
                max(0.0, deadline - now),
            )
        time.sleep(1.25)
    if xlock.try_acquire():
        disk = _load_1h_rank_disk(hour_key)
        if disk is not None and _1h_rank_usable(disk):
            xlock.release()
            return disk, None
        log.warning("BOARD 1H open-Nh xlock steal hour=%s after wait timeout", hour_key)
        return None, xlock
    return None, None


def _save_1h_rank_disk(hour_key: str, built: dict[str, Any]) -> None:
    """Persist usable 1H freeze so EXE restart can skip a full rebuild.

    Write-once for rets/vols; if an older file lacked hour-open ``px``, patch px only.
    Never create a plain-hour poison file when ``{hour}_rN.json`` already exists.
    """
    if not hour_key or not _1h_rank_usable(built):
        return
    try:
        existing = _find_1h_rank_disk(hour_key)
        path = existing if existing is not None else _1h_rank_disk_path(hour_key)
        # If caller passed plain hour but a rank-h file exists, always patch that.
        path.parent.mkdir(parents=True, exist_ok=True)
        px_in = {
            str(k): float(v)
            for k, v in dict(built.get("px") or {}).items()
            if float(v or 0) > 0
        }
        if path.exists():
            if px_in:
                try:
                    old_raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(old_raw, dict):
                        old_px = dict(old_raw.get("px") or {})
                        if not old_px or len(old_px) < len(px_in):
                            merged = dict(old_px)
                            merged.update(px_in)
                            old_raw["px"] = merged
                            tmp = path.with_suffix(path.suffix + ".tmp")
                            tmp.write_text(
                                json.dumps(old_raw, ensure_ascii=False),
                                encoding="utf-8",
                            )
                            os.replace(tmp, path)
                            log.info(
                                "BOARD 1H disk patch px hour=%s n_px=%d path=%s",
                                hour_key,
                                len(merged),
                                path.name,
                            )
                except Exception:
                    pass
            return
        payload = {
            "hour_key": hour_key,
            "rets": dict(built.get("rets") or {}),
            "vols": dict(built.get("vols") or {}),
            "px": px_in,
            "n_ok": int(built.get("n_ok") or len(built.get("rets") or {})),
            "n_scan": built.get("n_scan"),
            "build_sec": built.get("build_sec"),
            "source": "disk_1h_cache",
        }
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        log.warning("save 1H rank disk %s failed: %s", hour_key, e)


def _hour_open_px_from_candles(
    hour_ts: int, insts: Any
) -> dict[str, float]:
    """Local open(H): 1H open if on disk, else close of H-1. No tip refresh."""
    from .history import load_stored_candles

    want = int(hour_ts)
    prev = want - HOUR_MS
    out: dict[str, float] = {}
    for inst in list(insts or []):
        try:
            rows = load_stored_candles(str(inst), "1H") or []
        except Exception:
            continue
        by_ts: dict[int, list[str]] = {}
        chunk = rows[-72:] if len(rows) > 72 else rows
        for r in chunk:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        o, _src = _hour_open_from_1h(by_ts, want)
        if o is not None and o > 0:
            out[str(inst)] = o
            continue
        row_p = by_ts.get(prev)
        if row_p:
            try:
                c = float(row_p[4])
            except Exception:
                c = 0.0
            if c > 0:
                out[str(inst)] = c
    return out


def _memory_rank_px(hour_key: str) -> dict[str, float]:
    """Hour-open prices already ranked in memory. No disk read."""
    want = str(hour_key or "")
    if not want:
        return {}
    out: dict[str, float] = {}
    with _OPEN_NH_1H_LOCK:
        hits = [
            v
            for k, v in _OPEN_NH_1H_CACHE.items()
            if isinstance(v, dict)
            and (str(k) == want or str(k).startswith(want + "_r"))
        ]
    for hit in hits:
        for a, b in dict(hit.get("px") or {}).items():
            try:
                fv = float(b)
            except Exception:
                continue
            if fv > 0 and str(a) not in out:
                out[str(a)] = fv
    return out


def _ensure_entry_freeze_px(
    fr: dict[str, Any],
    *,
    hour_key: str,
    hour_ts: int,
    kind: str,
    open_px: dict[str, float] | None = None,
    allow_http: bool = True,
) -> dict[str, float]:
    """Fill missing freeze ``px`` (1H=hour open). Patches memory dict + write-once disk."""
    have = {
        str(k): float(v)
        for k, v in dict((fr or {}).get("px") or {}).items()
        if float(v or 0) > 0
    }
    n_rets = len((fr or {}).get("rets") or {})
    # Treat sparse maps as missing so we can upgrade from 1H cache / tip.
    if have and not (
        n_rets >= 8 and len(have) < max(8, int(n_rets * 0.5))
    ):
        return have
    k = str(kind or "").strip().lower()
    opens: dict[str, float] = dict(have)

    def _merge(src: dict[str, float] | None) -> None:
        for a, b in dict(src or {}).items():
            try:
                v = float(b)
            except Exception:
                continue
            if v > 0 and str(a) not in opens:
                opens[str(a)] = v

    _merge(open_px)
    if not allow_http:
        # Order is still ahead. Use the rank already in memory; write the file after.
        _merge(_memory_rank_px(hour_key))
        if opens:
            fr["px"] = opens
        log.info(
            "BOARD FREEZE px memory hour=%s n_px=%d (disk after order)",
            hour_key,
            len(opens),
        )
        return opens
    # Prefer same-hour 1H rank cache (built with tip) before local candle scan.
    if k == "1h" and len(opens) < max(8, int(n_rets * 0.5) if n_rets >= 8 else 1):
        try:
            disk1 = _load_1h_rank_disk(hour_key)
            if disk1 is not None:
                _merge(
                    {
                        str(a): float(b)
                        for a, b in dict(disk1.get("px") or {}).items()
                        if float(b or 0) > 0
                    }
                )
        except Exception:
            pass
    if k == "1h" and len(opens) < max(8, int(n_rets * 0.5) if n_rets >= 8 else 1):
        _merge(_hour_open_px_from_candles(int(hour_ts), (fr or {}).get("rets") or {}))
        # Tip-refresh missing insts only when still sparse (avoid 400× HTTP on cache miss-key).
        # allow_http=False: this hour's bj01 wave is not sent yet — do not block orders.
        if (
            allow_http
            and k == "1h"
            and len(opens) < max(8, int(n_rets * 0.5) if n_rets >= 8 else 1)
        ):
            need = [
                str(i)
                for i in ((fr or {}).get("rets") or {})
                if str(i) not in opens
            ]
            if need:
                try:
                    from .history import ensure_candles

                    for inst in need[:80]:
                        try:
                            rows = ensure_candles(
                                inst, "1H", limit=48, refresh_tip=True, tip_limit=12
                            )
                        except Exception:
                            continue
                        want = int(hour_ts)
                        for r in reversed(rows[-24:] if len(rows) > 24 else rows):
                            try:
                                if int(float(r[0])) != want:
                                    continue
                                o = float(r[1])
                            except Exception:
                                continue
                            if o > 0:
                                opens[str(inst)] = o
                            break
                except Exception:
                    pass
    if (
        not allow_http
        and k == "1h"
        and n_rets >= 8
        and len(opens) < max(8, int(n_rets * 0.5))
    ):
        log.info(
            "BOARD FREEZE px backfill deferred hour=%s n_px=%d (order first)",
            hour_key,
            len(opens),
        )
    if not opens:
        return {}
    # Still sparse after all sources — keep what we have but do not pretend complete.
    fr["px"] = opens
    try:
        _save_entry_freeze_disk(
            hour_key,
            kind=k or "1h",
            rets=dict((fr or {}).get("rets") or {}),
            vols=dict((fr or {}).get("vols") or {}),
            px=opens,
        )
    except Exception:
        pass
    if k == "1h":
        try:
            disk = _load_1h_rank_disk(hour_key)
            if disk is not None:
                # Only patch if 1H cache itself lacks px — never shrink a full map.
                if not dict(disk.get("px") or {}):
                    disk = dict(disk)
                    disk["px"] = opens
                    _save_1h_rank_disk(hour_key, disk)
            else:
                _save_1h_rank_disk(
                    hour_key,
                    {
                        "rets": dict((fr or {}).get("rets") or {}),
                        "vols": dict((fr or {}).get("vols") or {}),
                        "px": opens,
                        "n_ok": len((fr or {}).get("rets") or {}),
                    },
                )
        except Exception:
            pass
    log.info(
        "BOARD FREEZE px backfill hour=%s kind=%s n_px=%d",
        hour_key,
        k or "-",
        len(opens),
    )
    return opens


def _entry_freeze_usable(raw: dict[str, Any] | None, *, kind: str = "") -> bool:
    """Same-hour entry freeze is usable if it has enough rets (and optional kind)."""
    if not isinstance(raw, dict):
        return False
    rets = raw.get("rets") or {}
    if not isinstance(rets, dict) or len(rets) < 8:
        return False
    if kind:
        k = str(raw.get("kind") or "")
        if k and k != str(kind):
            return False
    return True


def _entry_freeze_disk_path(hour_key: str, kind: str) -> Path:
    safe = str(hour_key or "").replace(":", "").replace("/", "-")
    k = str(kind or "ticker").strip() or "ticker"
    return _runs() / "board_freeze_cache" / f"{safe}_{k}.json"


def _save_entry_freeze_disk(
    hour_key: str,
    *,
    kind: str,
    rets: dict[str, float],
    vols: dict[str, float],
    px: dict[str, float] | None = None,
    force: bool = False,
) -> bool:
    """Write-once entry freeze (ticker/1h). Restart must reuse — never mid-hour rebake.

    `px` = prices frozen with the board (1H: hour open; ticker: last at install).
    """
    if not hour_key or not _entry_freeze_usable({"rets": rets, "kind": kind}, kind=kind):
        return False
    path = _entry_freeze_disk_path(hour_key, kind)
    try:
        if path.exists() and not force:
            # Keep first stamp of the hour. If first lacked / sparse px, patch px only.
            if px:
                try:
                    old_raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(old_raw, dict):
                        old_px = {
                            str(a): float(b)
                            for a, b in dict(old_raw.get("px") or {}).items()
                            if float(b or 0) > 0
                        }
                        new_px = {
                            str(a): float(b)
                            for a, b in dict(px).items()
                            if float(b or 0) > 0
                        }
                        n_rets = len(old_raw.get("rets") or {})
                        # Upgrade when empty or clearly incomplete vs board size.
                        need_patch = (not old_px) or (
                            n_rets >= 8
                            and len(old_px) < max(8, int(n_rets * 0.5))
                            and len(new_px) > len(old_px)
                        )
                        if need_patch and new_px:
                            # Merge: keep any old keys, fill from new.
                            merged = dict(old_px)
                            merged.update(new_px)
                            old_raw["px"] = merged
                            tmp = path.with_suffix(path.suffix + ".tmp")
                            tmp.write_text(
                                json.dumps(old_raw, ensure_ascii=False),
                                encoding="utf-8",
                            )
                            os.replace(tmp, path)
                            log.info(
                                "BOARD FREEZE disk patch px hour=%s kind=%s n_px=%d",
                                hour_key,
                                kind,
                                len(old_raw["px"]),
                            )
                except Exception:
                    pass
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "hour_key": str(hour_key),
            "kind": str(kind or ""),
            "n_rets": len(rets),
            "rets": {str(k): float(v) for k, v in dict(rets or {}).items()},
            "vols": {str(k): float(v) for k, v in dict(vols or {}).items()},
            "px": {
                str(k): float(v)
                for k, v in dict(px or {}).items()
                if float(v or 0) > 0
            },
            "source": "disk_entry_freeze",
            "saved_bj": datetime.now(timezone(timedelta(hours=8))).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        }
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        log.info(
            "BOARD FREEZE disk save hour=%s kind=%s n_rets=%d n_px=%d path=%s",
            hour_key,
            kind,
            len(rets),
            len(payload["px"]),
            path.name,
        )
        return True
    except Exception as e:
        log.warning("save entry freeze disk %s failed: %s", hour_key, e)
        return False


def _load_entry_freeze_disk(hour_key: str, kind: str) -> dict[str, Any] | None:
    try:
        path = _entry_freeze_disk_path(hour_key, kind)
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if str(raw.get("hour_key") or "") != str(hour_key):
            return None
        if not _entry_freeze_usable(raw, kind=kind):
            return None
        return {
            "hour_key": str(hour_key),
            "kind": str(raw.get("kind") or kind),
            "rets": {str(k): float(v) for k, v in dict(raw.get("rets") or {}).items()},
            "vols": {str(k): float(v) for k, v in dict(raw.get("vols") or {}).items()},
            "px": {
                str(k): float(v)
                for k, v in dict(raw.get("px") or {}).items()
                if float(v or 0) > 0
            },
            "n_rets": int(raw.get("n_rets") or len(raw.get("rets") or {})),
            "source": f"disk:{path.name}",
        }
    except Exception as e:
        log.warning("load entry freeze disk %s failed: %s", hour_key, e)
        return None


def _freeze_px_snapshot(live: dict[str, Any], *, kind: str) -> dict[str, float]:
    """Prices frozen with the board: 1H = hour open only (never live last)."""
    k = str(kind or "").strip().lower()
    if k == "1h":
        src = live.get("open_px") or {}
        out: dict[str, float] = {}
        for inst, v in dict(src).items():
            try:
                pxv = float(v)
            except Exception:
                continue
            if pxv > 0:
                out[str(inst)] = pxv
        if out:
            return out
        # Rank map may still carry opens under ``px`` when open_px was not wired.
        meta_src = (live.get("rank") or {}).get("px") if isinstance(live.get("rank"), dict) else None
        for inst, v in dict(meta_src or {}).items():
            try:
                pxv = float(v)
            except Exception:
                continue
            if pxv > 0:
                out[str(inst)] = pxv
        return out
    src = live.get("px") or {}
    out = {}
    for inst, v in dict(src).items():
        try:
            pxv = float(v)
        except Exception:
            continue
        if pxv > 0:
            out[str(inst)] = pxv
    return out


def _load_1h_rank_disk(hour_key: str) -> dict[str, Any] | None:
    try:
        path = _find_1h_rank_disk(hour_key)
        if path is None or not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        # Accept plain hour or ``{hour}_rN`` stem vs freeze hour_key.
        file_hk = str(raw.get("hour_key") or path.stem or "")
        want = str(hour_key)
        if file_hk != want and not (
            file_hk.startswith(want + "_r") or want.startswith(file_hk + "_r")
        ):
            # Also allow file hour_key like 2026-09-30T03_r6 vs want 2026-09-30T03
            base_file = file_hk.split("_r")[0]
            base_want = want.split("_r")[0]
            if base_file != base_want:
                return None
        if not _1h_rank_usable(raw):
            return None
        return {
            "rets": dict(raw.get("rets") or {}),
            "vols": dict(raw.get("vols") or {}),
            "px": {
                str(k): float(v)
                for k, v in dict(raw.get("px") or {}).items()
                if float(v or 0) > 0
            },
            "n_ok": int(raw.get("n_ok") or len(raw.get("rets") or {})),
            "n_scan": raw.get("n_scan"),
            "build_sec": raw.get("build_sec"),
            "hour_key": hour_key,
            "from_disk": True,
        }
    except Exception as e:
        log.warning("load 1H rank disk %s failed: %s", hour_key, e)
        return None


def _hydrate_1h_cache(hour_key: str) -> dict[str, Any] | None:
    """Memory hit, else disk 鈫?memory."""
    with _OPEN_NH_1H_LOCK:
        hit = _OPEN_NH_1H_CACHE.get(hour_key)
        if hit is not None and _1h_rank_usable(hit):
            return hit
    disk = _load_1h_rank_disk(hour_key)
    if disk is None:
        return None
    with _OPEN_NH_1H_LOCK:
        _OPEN_NH_1H_CACHE[hour_key] = disk
    log.info(
        "BOARD 1H open-Nh restored from disk hour=%s n_ok=%s",
        hour_key,
        disk.get("n_ok"),
    )
    return disk


def _quote_vol_row(row: list[str]) -> float:
    """USDT quote volume (OKX candle ``volCcyQuote``) — live/BT ``min_vol`` unit."""
    try:
        if len(row) > 7 and row[7] not in ("", None):
            return float(row[7])
        if len(row) > 6:
            return float(row[6]) * float(row[4])
    except Exception:
        return 0.0
    return 0.0


def _board_vol_scale_forming_h1() -> bool:
    """Pre-hour stage: inflate incomplete H-1 tip → full-hour vol estimate.

    Override ``BOARD_VOL_SCALE_H1=0`` to disable (raw tip only).
    """
    raw = (os.getenv("BOARD_VOL_SCALE_H1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _forming_h1_vol_scale(
    hour_ts: int, *, now_ms: int | None = None
) -> float | None:
    """Scale factor for still-forming H-1 when staging the next hour open.

    Window stays ``[H-24h, H)``; only the last closed-to-be bar (``H-1``) is
    inflated: ``tip_vol * HOUR_MS / elapsed``. Returns ``None`` once ``H`` has
    opened (no estimate — bar should already be complete on the exchange).
    """
    if not _board_vol_scale_forming_h1():
        return None
    hour_ts = int(hour_ts)
    if now_ms is None:
        now_ms = int(datetime.now(BJ).timestamp() * 1000)
    now_ms = int(now_ms)
    if now_ms >= hour_ts:
        return None
    h1 = hour_ts - HOUR_MS
    elapsed = now_ms - h1
    if elapsed <= 0:
        return None
    # Stage only runs in the last ~BOARD_1H_STAGE_SEC of H-1; clamp extremes.
    elapsed = max(60_000, min(int(elapsed), HOUR_MS))
    scale = float(HOUR_MS) / float(elapsed)
    return min(scale, 1.5)


def _trailing_quote_vol_24h_disk(
    hour_ts: int,
    insts: list[str] | tuple[str, ...] | set[str],
    *,
    fill_gaps: bool = True,
    scale_forming_h1: bool = False,
    now_ms: int | None = None,
) -> dict[str, float]:
    """BT ``board_open_nh`` / ``_vol_range``: sum 1H ``volCcyQuote`` on ``[H-24h, H)``.

    Always reads local candle store (not tip-truncated stage caches). Missing hours
    in the window are filled via ``ensure_candles`` when ``fill_gaps`` so live
    thin/freeze vols match the backtest panel.

    ``scale_forming_h1`` (live pre-hour stage only): refresh tip of the still-
    forming H-1 bar and inflate its quote-vol by elapsed fraction so freeze
    Top250/thin ≈ BT after the bar closes — without blocking ``:00`` on HTTP.
    """
    hour_ts = int(hour_ts)
    vol_from = hour_ts - DAY_MS
    h1 = hour_ts - HOUR_MS
    if now_ms is None:
        now_ms = int(datetime.now(BJ).timestamp() * 1000)
    now_ms = int(now_ms)
    scale = (
        _forming_h1_vol_scale(hour_ts, now_ms=now_ms) if scale_forming_h1 else None
    )
    # Forming H-1 may sit on disk as a stale partial — force tip when scaling.
    force_tip = bool(scale is not None)
    out: dict[str, float] = {}
    n_gap = 0
    n_fill = 0
    n_scaled = 0
    for inst in insts:
        inst_s = str(inst or "")
        if not inst_s:
            continue
        try:
            stored = load_stored_candles(inst_s, "1H") or []
        except Exception:
            stored = []
        rows = _1h_rows_keep_recent(stored, need_ts=hour_ts)
        by_ts: dict[int, list[str]] = {}
        for r in rows:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        miss = 0
        t = vol_from
        while t < hour_ts:
            if t not in by_ts:
                miss += 1
            t += HOUR_MS
        if (miss > 0 and fill_gaps) or force_tip:
            if miss > 0 and fill_gaps:
                n_gap += 1
            try:
                ensured = ensure_candles(
                    inst_s,
                    "1H",
                    limit=max(48, miss + 36),
                    min_bars=24,
                    refresh_tip=True,
                    tip_limit=8 if force_tip else 100,
                )
                if ensured:
                    n_fill += 1
                    rows = _1h_rows_keep_recent(ensured, need_ts=hour_ts)
                    by_ts = {}
                    for r in rows:
                        try:
                            by_ts[int(float(r[0]))] = r
                        except Exception:
                            continue
            except Exception as e:
                log.warning("vols BT-parity ensure %s: %s", inst_s, e)
        vol = 0.0
        t = vol_from
        while t < hour_ts:
            row = by_ts.get(t)
            if row:
                qv = _quote_vol_row(row)
                if scale is not None and t == h1 and qv > 0:
                    qv *= scale
                    n_scaled += 1
                vol += qv
            t += HOUR_MS
        out[inst_s] = float(vol)
    if n_gap or n_fill or (scale is not None and n_scaled):
        log.info(
            "BOARD vols BT-parity disk hour_ts=%s n=%d gap_inst=%d ensured=%d "
            "h1_scale=%s scaled=%d",
            hour_ts,
            len(out),
            n_gap,
            n_fill,
            f"{scale:.4f}" if scale is not None else "-",
            n_scaled,
        )
    return out


def _vol_ccy_row(row: list[str]) -> float:
    """Base-coin volume (OKX candle ``volCcy``). Not used for min_vol gates."""
    try:
        if len(row) > 6 and row[6] not in ("", None):
            return float(row[6])
    except Exception:
        return 0.0
    return 0.0


def _ticker_quote_vol_usdt(t: dict[str, Any]) -> float:
    """USDT 成交额 proxy from ticker (SWAP has no volCcyQuote24h).

    Official ``volCcy24h`` is **base-coin** volume over ~24h. Converting with
    **only** ``last`` understates USDT turnover after dumps (and overstates after
    pumps), because that base volume was traded across the path — e.g. MET can
    fail live min_vol while 1H ``volCcyQuote`` sum still clears 2M.

    Use mid(open24h, last) when both exist (fallback: last, then open24h).
    """
    try:
        last = float(t.get("last") or 0)
        open24 = float(t.get("open24h") or t.get("sodUtc0") or 0)
        vol_ccy = float(t.get("volCcy24h") or 0)
    except Exception:
        return 0.0
    if vol_ccy <= 0:
        return 0.0
    if last > 0 and open24 > 0:
        px = 0.5 * (last + open24)
    elif last > 0:
        px = last
    elif open24 > 0:
        px = open24
    else:
        return 0.0
    return vol_ccy * px


def _bj_hour_open_ms(now: datetime | None = None) -> tuple[str, int]:
    dt = now or datetime.now(tz=BJ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BJ)
    else:
        dt = dt.astimezone(BJ)
    hour_open = dt.replace(minute=0, second=0, microsecond=0)
    return hour_open.strftime("%Y-%m-%dT%H"), int(hour_open.timestamp() * 1000)


log = logging.getLogger("okxuai.live_board_crush")
PREFIX = "bc"  # clOrdId prefix
PUBLIC = (os.getenv("OKX_BASE_URL") or "https://www.okx.com").rstrip("/")
# After open, OKX pos can lag 鈥?do not drop legs / lock session / flatten orphans yet
_POS_SYNC_GRACE_SEC = 120.0
# Legacy: older builds queued close_resolve_pending for up to 3 polls; v0.5.53+ classifies immediately.
_CLOSE_RESOLVE_MAX_ATTEMPTS = 3


def _runs() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_account_id(account_id: str) -> str:
    s = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(account_id).strip())
    return s[:64] or "default"


def account_state_key(account_id: str) -> str:
    """Normalized state-dir key; empty id 鈫?'_root' (runs/)."""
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
                raise SystemExit(
                    f"account state dir conflict: {prev!r} vs {label!r} both use root runs/"
                )
            raise SystemExit(
                f"account state dir conflict: {prev!r} vs {label!r} both use "
                f"runs/accounts/{key}/ — rename env stem or set BOARD_ACCOUNT_ID"
            )
        seen[key] = label



def account_runs_dir(account_id: str = "") -> Path:
    """Per-account state dir under runs/accounts/<id>/; empty id 鈫?runs/."""
    base = _runs()
    if not (account_id or "").strip():
        return base
    p = base / "accounts" / _safe_account_id(account_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load_recommend() -> dict[str, Any]:
    runs = _runs()
    # Prefer BOARD_RECOMMEND, else flip05 trail (F_sl10 retired 2026-09-16).
    pref = (os.getenv("BOARD_RECOMMEND") or "").strip()
    candidates: list[Path] = []
    if pref:
        p = Path(pref)
        candidates.append(p if p.is_absolute() else runs / p.name)
    candidates.append(runs / "recommend_F_flip05_trail.json")
    path: Optional[Path] = None
    for c in candidates:
        if c.exists():
            path = c
            break
    defaults: dict[str, Any] = {
        "name": "F_flip05_trail_a3g05_rank6",
        "sl": 0.10,
        "tp": 0.0,
        "top_n": 5,
        "lever": 5.0,
        "anytime_board": True,
        "max_slots": 8,
        "max_hold_h": 18,
        "no_entry_window": True,
        "equity0": 500.0,
        "board_rank_h": 6,
        "day_flow_mode": "flip_long_up",
        "day_flow_btc_thr": 0.005,
        "trail_arm": 0.03,
        "trail_gap": 0.005,
        "trail_cool_h": 4.0,
        "gates": {
            "kinds_allow": ["crush_short_lose", "crush_long_gain"],
            "bj_hour_allow": list(range(24)),
            "min_disp": 0.08,
            "min_vol": 2e7,
            "min_abs_ret": 0.05,
            # 0 = no upper |r| cap
            "max_abs_ret": 0.0,
            "skip_dd_6h": 0.10,
            "skip_btc_up": False,
        },
        "live_cfg": {},
    }
    if path is not None and path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            defaults.update({k: raw[k] for k in raw if k != "windows"})
            live = raw.get("live_cfg") or {}
            defaults.update(live)
            if raw.get("gates"):
                defaults["gates"] = raw["gates"]
            defaults["_recommend_path"] = str(path)
            log.info("loaded recommend %s", path.name)
        except Exception as e:
            log.warning("load recommend %s failed: %s", path, e)
    return defaults


@dataclass
class LiveBoardConfig:
    bj_hours: tuple[int, ...] = tuple(range(24))
    top_n: int = 5
    lever: float = 5.0
    sl_pct: float = 0.10
    # Price take-profit % (NO_FIXED_TP_PCT = fixed TP OFF). A/C use trail only;
    # loader forces tp_pct=0 when trail_arm>0 — intentional, not a missing key.
    tp_pct: float = NO_FIXED_TP_PCT
    # True: every BJ hour (within entry_window); False: only bj_hours
    anytime_board: bool = True
    # Max concurrent short legs (sizing divisor when anytime / always for slot budget)
    max_slots: int = 8
    min_disp: float = 0.08
    min_vol: float = 2e6
    min_abs_ret: float = 0.05
    # <=0 or >=10 → no upper |r| cap (eff treated as 1e9)
    max_abs_ret: float = 0.30
    # Skip if (prior-6H high − open)/high >= thr (0=off)
    skip_dd_6h: float = 0.0
    # Long-only override; None = follow skip_dd_6h; 0 = off for longs (shorts unchanged)
    skip_dd_6h_long: float | None = None
    # 开多需近 2 根已收盘 1H 连涨；开空需连跌（与 BT entry_prior_2h_trend 对齐）
    entry_prior_2h_trend: bool = False
    # 相对 BTC 近 N 分钟滞后超过 thr 则顺延（BT entry_btc_lag_* / 台账 blag）
    entry_btc_lag_skip: float = 0.0
    entry_btc_lag_min: int = 5
    entry_btc_lag_long_only: bool = False
    entry_skip_prior1h_ext: float = 0.0
    entry_skip_prior1h_ext_short_only: bool = False
    skip_btc_up: bool = False
    # Short board: raw open-Nh TopN must each be 鈮?-min_abs_ret before any entry
    require_top_n_all_abs: bool = False
    seed_equity: float = 500.0
    max_margin_usdt: float = 500.0  # screenshot F@5x/500U ceiling per entry
    td_mode: str = "cross"
    poll_sec: float = 30.0
    # After any exit: block NEW entries for this many seconds (BT fill_ok_after).
    # None = legacy same as poll_sec. 0 = off (D/A bj01 baseline).
    entry_refill_wait_sec: float | None = None
    entry_window_sec: int = 8 * 60  # open within 8min after BJ hour
    # True: ignore 8min gate + session_done; refill free slots any time in the hour (TP鍚庡啀寮€)
    no_entry_window: bool = False
    # Block NEW entries in the last N seconds of the BJ hour (:00 still allowed).
    # e.g. 480 鈫?:52鈥?59; manage/hold/TP/SL continue. Independent of no_entry_window.
    entry_block_last_sec: int = 0
    # When True: last-N is soft — freeze candidates may still open if still on
    # soft TopN (board_rank_1h → hour freeze; legacy → ticker). Hard block if False.
    entry_block_last_require_live: bool = False
    universe_n: int = 40
    # BT liquid_n: after min_vol, keep Top-N by trailing 1H quote-vol (board_rank_1h).
    # Not a pre-cut of the candle universe; ticker-liquid only if board_rank_1h=False.
    deny_universe_n: int = 250
    dry_run: bool = False
    require_hedge: bool = True
    # Seconds. MAX_HOLD_OFF_SEC (0) = time-flat DISABLED. If recommend omits
    # max_hold_*, loader uses LIVE_MAX_HOLD_DEFAULT_SEC — A/C set max_hold_h=0.
    max_hold_sec: float = LIVE_MAX_HOLD_DEFAULT_SEC
    # Cool-off: avg SL-leg fraction of last 5 completed boards >= threshold 鈫?skip
    cool_enabled: bool = False
    cool_past5_sl: float = 0.40
    # After a per-leg stop-loss, block re-entry on that inst.
    # sl_cool_bj_day: until the next BJ midnight of the hit (ledger). Else sl_inst_cool_sec.
    sl_inst_cool_enabled: bool = True
    sl_inst_cool_sec: float = 3600.0
    sl_cool_bj_day: bool = False
    # BJ 00:00 wipe sl/div/trail/consec cools (ledger daily_reset_cool). Default off.
    daily_reset_cool: bool = False
    # Consecutive SL without TP between: streak>=cap -> entry cool.
    # consec_sl_flat: same-side legs that are still losing (ledger consec_flat).
    consec_sl_enabled: bool = True
    consec_sl_cap: int = 3
    consec_sl_cool_sec: float = 12 * 3600.0
    consec_sl_flat: bool = True
    # Skip short leg when next/current funding rate is below this (e.g. -0.1%)
    funding_filter_enabled: bool = False
    funding_min_rate: float = -0.001
    # Near settlement, if next rate <= this (shorts pay), open a long hedge (may exceed slots)
    funding_hedge_enabled: bool = False
    funding_hedge_max_rate: float = -0.001
    funding_hedge_lead_sec: float = 600.0
    funding_hedge_max_lever: float = 20.0
    # Full-board rank, skip WF deny list at entry (deny_skip)
    deny_skip_enabled: bool = False
    deny_file: str = "universe_wf_deny.json"
    # Skip newly listed USDT-SWAP until age >= days (椤哄欢涓嶅崰 TopN); 0=off
    min_list_age_days: float = 0.0
    # True: OCO TP/SL 瑙﹀彂鍚庢寕闄愪环(ordPx=trigger)锛汧alse: 甯備环(-1)
    tp_sl_limit_ord: bool = True
    # True: poll-chase TP trigger (legacy). Default off 鈥?TP is resting reduce-only limit.
    tp_sl_trigger_chase: bool = False
    # True: software poll+market SL (legacy). Default off 鈥?exchange conditional SL with market (-1).
    sl_soft_market: bool = False
    # Multi-account: TP limit ordPx offset by N ticks; 0=off (no account gap)
    tp_limit_stagger_ticks: int = 0
    # Account slot; >=0 explicit, -1=auto from accounts/*.env order
    tp_limit_stagger_slot: int = -1
    # Same-account: split TP into N limits across band; 1=single order at tp%
    tp_limit_split_n: int = 1
    # Legacy tick gap when band_pct=0
    tp_limit_split_ticks: int = 1
    # Half-width around tp_pct for limit ladder; 0=exact tp%
    tp_limit_band_pct: float = 0.0
    # After TP: block same-inst until last retraces this frac from exit (0=off)
    # short: last >= exit*(1+pct); long: last <= exit*(1-pct)
    tp_pullback_pct: float = 0.0
    # If True: keep walking losers after raw TopN until top_n legs pass gates
    walk_down_fill: bool = False
    # Reject TopN 琛ヤ綅 that only appear because prior TopN rose (short) / fell (long)
    board_displace_filter: bool = False
    # After first fake-displace hit, keep blocking this many seconds; then allow if still on TopN
    board_displace_block_sec: float = 3600.0
    # Freeze open-Nh rank at BJ hour open for the whole hour (BT frozen-board parity).
    # Entry px still uses live last; only rets/vols ranking is frozen.
    board_freeze_hour: bool = False
    # Rank via 1H open(H)/open(H-Nh) + trailing quote-vol Top250 (BT board_open_nh).
    # True = then-liquidity Top250 same as BT; False = ticker last/open24h (legacy).
    board_rank_1h: bool = False
    # Lookback hours for 1H open/open-Nh rank (24 = exchange-like; A/C recommend uses 6).
    board_rank_h: int = 24
    # Day-flow side switch (flip_long_up / block_short_up / off)
    day_flow_mode: str = "off"
    day_flow_btc_thr: float = 0.0
    # Trailing stop: arm when peak_ret>=trail_arm; floor=peak-gap; fixed tp off
    trail_arm: float = 0.0
    trail_gap: float = 0.005
    # Between full ticks: trail runs once per closed 1m (0 = off, full poll only).
    # Peak is that minute's high (long) or low (short). The resting exchange
    # stop (original or amended) is the exit when price touches it. If the
    # close is already through a new floor that cannot be hung, market-close.
    trail_fast_sec: float = 1.0
    # Floor at least this far under peak (eff_gap=max(gap,min_dist)); 0=gap only
    trail_min_dist: float = 0.0
    trail_cool_h: float = 0.0
    # Hard block new entries after N SL exits same BJ day (0=off; BT daily_sl_cap)
    daily_sl_cap: int = 0
    # When day_sl_count first hits daily_sl_cap, flatten same-side underwater legs
    # (BT daily_sl_flat). Winners on that side stay.
    daily_sl_flat: bool = False
    # Major reclaim / flat shorts when BTC day_open ret >= thr
    major_reclaim_day_open: bool = False
    flat_short_on_major_up: bool = False
    major_up_sticky_day: bool = False
    skip_major_up: float = 0.0
    # majors_up detect mode for reclaim/flat/block (BT skip_major_mode):
    # both | either | btc | eth — independent of majors_ref (hedge thr)
    skip_major_mode: str = "both"
    # 历史名字 flip_long。基线实际：涨过日开且多阈值还没接管时停开。
    # 不写 hedge_flow_side=long，不下多单。侧向翻不成多。禁止改成追多。
    major_up_flip_long: bool = False
    # Exclusive day-up track: "1s"|"ugs"|"ugl"|"ull"|"uls"|"" (okxuai.f_major_up).
    # Prefer this over stacking the legacy bools below.
    major_up_policy: str = ""
    # Legacy bools — resolved to one major_up_policy at load; do not stack tracks.
    major_up_short_gainers: bool = False
    major_up_long_gainers: bool = False
    major_up_long_losers: bool = False
    major_up_thr_no_entry: bool = False
    # Extra BTC day-open ret gate for flip-long stub only (flat still uses mode)
    major_flip_long_min_btc: float = 0.0
    # Flatten all open legs at BJ calendar day open
    flat_all_bj_open: bool = False
    # BJ day open: flatten only underwater legs (BT flat_loss_bj_open)
    flat_loss_bj_open: bool = False
    # Cross-day carry: keep overnight legs through first BJ 1H; at that bar's
    # close, flatten if price not better than hour open (long: c>o, short: c<o).
    # Overrides flat_loss_bj_open when both set.
    flat_bj_carry_1h: bool = False
    # hedge_day_open majors thr: fixed both (≥2 of BTC/ETH/SOL); avg/btc removed
    majors_ref: str = "both"
    day_flow_btc_thr_short: float = 0.0  # 0 → use day_flow_btc_thr
    # majors_align day regime (tight block + green trail)
    day_pnl_regime: bool = False
    day_regime_anchor: str = "majors_align"
    day_regime_tight_block_entry: bool = False
    day_regime_red_thr: float = 0.0
    day_regime_recover_thr: float = 0.0
    # 1 = 豪放与侧向同一条线。>1 才按倍数放宽（日初收紧，跌回侧向线才收回）。
    day_loose_thr_mult: float = 1.0
    trail_wide_if_acct_green: bool = False
    sl_sibling_flat: bool = False
    # 同向先开 1 笔。还亏着不加仓；止损则本小时同向不再开。
    wave_probe: bool = False
    # 跳过榜上最极端的前 N 只。0=关。
    skip_board_head: int = 0
    # 打板基线 bj01：仅 BJ 指定小时开仓（默认 0/1），每波最多 wave_n。
    bj01_rev_entry: bool = False
    bj01_entry_hours: tuple[int, ...] = (0, 1)
    bj01_wave_n: int = 3
    # >0：本波最多新开这么多只，总仓位仍是 max_slots。0=wave_n−已持仓。
    bj01_new_per_wave: int = 0
    # >0：每仓保证金 = 总权益×frac/max_slots（总权益=剩余+已锁）。0=本波剩余权益均摊。
    fixed_slot_frac: float = 0.0
    # 风险仓：下单权益 = seed + frac×(totalEq−seed)；超额不参与加仓。0=关（全复利）。
    # 实盘不挪资金，只改仓位口径（与 BT risk_sleeve_frac 同公式）。
    risk_sleeve_frac: float = 0.0
    risk_sleeve_seed: float = 0.0  # ≤0 → seed_equity
    bj01_dom_amp_ratio: float = 1.0
    bj01_skip_h1_after_h0_long_div: bool = False
    bj01_skip_head_long_only: bool = False
    # BT parity: |open-Nh| floor, 1H turn thr, scan cap, pad opposite pool
    bj01_min_abs_ret: float = 0.02
    # 0=off. Also require |ticker≈open24| ≥ thr (open(H)/open(H-24h)-1).
    bj01_ticker_24h_min_abs: float = 0.0
    # 0=off. Skip longs whose frozen |open-Nh| ≥ this (shorts unchanged).
    bj01_long_max_abs_ret: float = 0.0
    # "" | no_long | skip — mix (no dominate) policy. Default "" = merge both.
    bj01_mix_policy: str = ""
    bj01_turn_thr: float = 0.0
    bj01_scan_n: int = 80
    bj01_pad_other: bool = True
    # True: same board pick as D, but flip side — 涨榜开空 / 跌榜开多（A 相对 D）。
    bj01_invert_entry: bool = False
    # skip_mild_thin | size_thin | "" — D baseline uses skip_mild_thin
    bj01_thin_mode: str = ""
    bj01_thin_vol_pct: float = 0.5
    bj01_mild_ar: float = 0.10
    bj01_thin_size_mult: float = 0.5
    # A hourly probes (default off; D unchanged).
    bj01_day_side_sticky: bool = False
    bj01_thin_skip_when_unreliable: bool = False
    bj01_next_hour_cool_after_long_wash: bool = False

    # 峰值停 N 分钟且 peak<cap 且仍红 → 平（打板基线 60/0.01）。
    peak_stall_min: float = 0.0
    peak_stall_cap: float = 0.01
    # 浅峰+深 MAE 仍红 → 平（D 基线 sm08L：thr=0.08 / peak_cap=0.01 / long_only）。
    shallow_mae_thr: float = 0.0
    shallow_mae_peak_cap: float = 0.01
    shallow_mae_long_only: bool = False
    # ACT 形：峰 ∈ [lo, hi) 且 MAE≥thr 仍红 → 平。thr=0 关（默认关）。
    soft_peak_mae_thr: float = 0.0
    soft_peak_mae_lo: float = 0.01
    soft_peak_mae_hi: float = 0.02
    soft_peak_mae_long_only: bool = True
    # CT shape early flat. 0 min = off. Fire only while hold is still under max.
    ct_shape_min: float = 0.0
    ct_shape_peak_cap: float = 0.01
    ct_shape_stuck_rc: float = 0.01
    ct_shape_close_rc: float = 0.03
    ct_shape_min_mae: float = 0.03
    ct_shape_win_down: int = 15
    ct_shape_win_net: float = 0.01
    ct_shape_net_last: float = 0.0
    ct_shape_max_bounce: float = 0.0
    ct_shape_no_touch: bool = False
    ct_shape_max_hold_min: float = 0.0
    ct_shape_min_hold_min: float = 0.0
    ct_shape_min_peak: float = 0.0
    ct_shape_long_only: bool = True
    # 多单：开仓后下一小时收盘仍满足 VIRTUAL 形状则市价平。默认关。
    vh_exit: bool = False
    # 多单：满 4 小时早段高点仍在、ETH 没收阴、最后一小时下跌步≥30 则市价平。默认关。
    park4_exit: bool = False
    # 多单：下一小时最后一根仍满足冲高后回不去，则市价平。默认关。
    fade3_exit: bool = False
    # 多单：满 10 小时「峰后任意时刻反抽开仓附近再跌回起涨」（ACT 形）则市价平。默认关。
    act10_exit: bool = False
    # 多单：贴种子两段磨（首小时MAE≥3%+触3%后再磨≥600m+峰<0.5%+MAE≥6%+仍红+未收复）→市价平。默认关。
    # 设计种子 WIF 2025-01-01。
    wif_exit: bool = False
    # 多单 soft8：前2h软峰≥1%且首次摸1%≥8m；持仓≥4h；峰<3%；rc≤−5%仍红；
    # 首次rc≤−1%后未收复 → 市价平。峰≥3%作废。设计种子 AAVE 2025-01-20。默认关。
    aave_exit: bool = False
    # 多单 PNUT：首2h软峰≥1%且首触1%≤15m；峰<3%；mae≥3%后收盘曾>−2%；
    # 首次mae≥5% hold≥600 仍红 → 市价平。不因回本作废。设计种子 PNUT 2025-01-13。默认关。
    pnut_exit: bool = False
    # 多单 FART：峰曾≥0.5%且始终<1%；首60m mae≥2%；mae2后收盘曾>−1%；
    # mae3后至开火收盘从未>−1.5%；hold≥60 且 mae≥5% 且 rc≤−5% → 市价平。
    # 设计种子 FARTCOIN 2025-02-23。默认关。
    fart_exit: bool = False
    # 空浅卡死横磨 BERA：h60 mae≥3%；峰<0.4%；mae3后hold≥30须soft；
    # soft后mae≥4.5%作废；深套rc≤−3%分钟≤25；90–120须soft；hold≥120+soft后≥30m；
    # 开火 mae∈[3%,4.5)∧rc≤−2%。设计种子 BERA 2025-02-09 short。默认关。
    bera_exit: bool = False
    # 多单 CAP 软峰瀑布：峰∈[2%,3)；峰后收盘曾≥+1%；hold∈[35,65)；
    # mae≥5% 且 rc≤−5%仍红 → 市价平。峰≥3%作废。设计种子 CAP 2026-10-26。默认关。
    cap_exit: bool = False
    # 空 DOOD 软峰反转：峰∈[1.8%,3) 且峰时刻≤15m；峰后 mae≥3%；
    # hold∈[10,40)；mae≥5% 且 rc≤−3%仍红 → 市价平。峰≥3%作废。
    # 设计种子 DOOD 2026-10-27 short。默认关。
    dood_exit: bool = False
    # 空：峰<0.6%；首次收盘逆≥1%在[5,15]m；前60m最大收盘逆≥3.5%；
    # 首次收盘逆≥4.9%落在[80,150]m（禁更早破5%）；破5%前未收复；当根仍红→市价平。
    # 设计种子 AIXBT 2025-01-11 short。默认关。
    aixbt_exit: bool = False
    # 只拿榜上前 N 名（1 起算，含 head skip）。0=关。
    max_board_pick_rank: int = 0
    # 空：上一根已收盘 1H 与开仓方向相反则顺延。
    skip_short_prior1h_against: bool = False
    # 多：还须出现在短窗 rank_h 涨榜 TopN。0=关。
    long_require_rank_h: int = 0
    long_require_top_n: int = 5
    # ugl_dom：冻涨可开相对冻跌的振幅倍数 / 数量领先（margin 2 → 至少多 3）
    dom_amp_ratio: float = 1.0
    dom_count_margin: int = 0
    # True：双向冻榜（涨强开多 / 跌强开空 / 中间不开）
    dom_bidirectional: bool = False
    # 每次轮询最多新开几笔。0=一次补满。
    max_new_per_poll: int = 0
    # 只限制整点那一下新开几笔。0=关。之后的轮询照常补。
    max_new_at_open: int = 0
    # 还没有同向盈利仓时，先不拿最极端的一只。
    defer_board_head: bool = False
    day_green_trail_arm: float = 0.0
    day_green_trail_gap: float = 0.0
    # major_flat extras (BT)
    major_flat_min_btc: float = 0.0
    major_flat_only_if_flow_long: bool = False
    major_flat_short_cool_h: float = 0.0
    # After short SL: block new shorts rest of BJ day
    short_sl_board_cool_bj_day: bool = False
    # On hedge side flip: free this many slots via oldest losing opposite legs
    hedge_flip_free_slots: int = 0
    # divx (short-window divergence flat)
    div_exit_thr: float = 0.0
    div_entry_thr: float = 0.0
    div_entry_max_lead: float = 0.0
    div_exit_min_btc: float = 0.0
    div_exit_min_hold_sec: float = 0.0
    div_cool_h: float = 0.0
    div_exit_keep_profit: bool = True
    div_lookback_h: float = 2.0
    div_keep_when_loose: bool = False
    # Book label A|C (logging / lock); empty = legacy flip05
    book_id: str = ""
    # Multi-account: namespaces state/latest under runs/accounts/<id>/
    account_id: str = ""
    # Daily loss melt: block new entries when totalEq down >= frac from BJ intraday peak
    daily_loss_enabled: bool = False
    daily_loss_frac: float = 0.0
    # True: melted until BJ 0:00; False: resume when totalEq recovers above melt line
    daily_loss_cross_day: bool = True
    # After N SL exits same BJ day, new-entry margin 脳 mult (0 cap = off)
    daily_sl_soft_enabled: bool = False
    daily_sl_soft_cap: int = 0
    daily_sl_soft_mult: float = 0.5
    # BTC BJ-day MA regime 鈫?long/short/range board
    trend_dir_enabled: bool = False
    trend_inst: str = "BTC-USDT-SWAP"
    trend_ma_fast: int = 50
    trend_ma_slow: int = 200
    trend_regime_rule: str = "stack"
    trend_bull_mode: str = "long"
    # Consecutive BJ loss-days 鈫?block entries (+ optional flatten)
    loss_day_streak_enabled: bool = False
    loss_day_streak_cap: int = 0
    loss_day_streak_flat: bool = False
    # Full book (n>=max_slots) and >=frac legs underwater 鈫?flatten all + block until BJ 0:00
    fullbook_loss_enabled: bool = False
    fullbook_loss_frac: float = 0.75
    fullbook_loss_flat: bool = True
    # Condition must hold this many seconds before ARM (0 = immediate)
    fullbook_loss_hold_sec: float = 3600.0
    recommend_path: str = ""


@dataclass
class LegState:
    inst_id: str
    cl_ord_id: str
    entry: float
    sl: float
    sz: float
    opened_ts: float
    session_key: str
    tp: float = 0.0
    side: str = "short"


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
    # inst_id -> {px, side} after TP; clear when pullback allows reentry
    tp_pullback_anchor: dict[str, Any] = field(default_factory=dict)
    # inst_id -> {leg, attempts, first_ts} while awaiting fills to classify exit
    close_resolve_pending: dict[str, Any] = field(default_factory=dict)
    consec_sl_streak: int = 0
    consec_sl_cool_until: float = 0.0
    # funding long-hedges: inst -> {sz, settle_ts, orig_lever, boosted_lever, opened_ts}
    funding_hedges: dict[str, Any] = field(default_factory=dict)
    # BJ calendar day key for daily loss melt (totalEq vs intraday peak)
    day_key: str = ""
    day_start_eq: float = 0.0
    # Intraday peak totalEq (BJ day); melt line = peak * (1 - daily_loss_frac)
    day_peak_eq: float = 0.0
    day_melted: bool = False
    day_melt_unfreeze_n: int = 0
    day_sl_count: int = 0
    loss_day_streak: int = 0
    day_end_eq_prev: float = 0.0
    # Last equity observed on day_key (persisted). Used as prior-day end on BJ roll
    # so overnight offline gaps are not mis-attributed to yesterday's PnL.
    day_mark_eq: float = 0.0
    last_regime: str = ""
    # Full-book loss circuit: block new entries until next BJ day (0:00 reset)
    fullbook_loss_blocked: bool = False
    # Unix ts when fullbook loss condition first became true (0=cleared)
    fullbook_loss_since: float = 0.0
    # inst_id -> unix until trail cool blocks re-entry
    trail_cool_until: dict[str, float] = field(default_factory=dict)
    # BJ day key when majors-up sticky blocks new shorts
    major_block_day: str = ""
    # BTC/ETH/SOL BJ day-open (first 1m open; BT 基线1m). Key |bj1m.
    btc_bj_day_open: float = 0.0
    btc_bj_day_open_key: str = ""
    eth_bj_day_open: float = 0.0
    eth_bj_day_open_key: str = ""
    sol_bj_day_open: float = 0.0
    sol_bj_day_open_key: str = ""
    # hedge_day_open sticky side (long|short); empty → default short
    hedge_flow_side: str = ""
    hedge_flow_day: str = ""
    day_regime_tight: bool = False
    day_trail_wide: bool = False
    # side -> unix hour bucket while wave_probe blocks that side
    wave_probe_block_hour: dict[str, int] = field(default_factory=dict)
    # BJ day when short_sl_board_cool armed
    short_sl_board_cool_day: str = ""
    # Unix ts until new shorts blocked after major_flat
    major_flat_short_cool_until: float = 0.0
    # Unix ts: block NEW entries until this time (BT fill_ok_after = t_hit + poll_sec)
    fills_ok_after: float = 0.0
    # Sticky board freeze for major_up_short/long_gainers|long_losers (ugs|ugl|ull).
    # day_up_freeze_* = sticky day board after majors thr-long (mode=ugs|ugl|ull|uls).
    # Not shared with thr_no_entry_day (baseline block has no board).
    day_up_freeze_day: str = ""
    day_up_freeze_mode: str = ""  # "" | "ugs" | "ugl" | "ull" | "uls" | "ugl_dom"
    day_up_freeze_rets: dict[str, float] = field(default_factory=dict)
    day_up_freeze_vols: dict[str, float] = field(default_factory=dict)
    # ugl_dom: "" | "long" | "short" (day freeze) | "block" (this hour only)
    day_up_dom_ok: str = ""
    # BJ hour key of last ugl_dom dominate attempt (block is hour-scoped, not day-sticky).
    day_up_dom_hour: str = ""
    # Baseline sticky: majors_thr_long@day_flow_thr → no new entries rest of BJ day
    thr_no_entry_day: str = ""
    # BJ hour key already used for the hour-open entry cap (max_new_at_open).
    open_batch_hour: str = ""
    # bj01 waves already opened this BJ day: ["YYYY-MM-DD:0", ...]
    bj01_waves_done: list[str] = field(default_factory=list)
    # BJ days where H0 long was div_exit before 01:00 → skip H1 wave
    bj01_h0_long_div_days: list[str] = field(default_factory=list)
    # A hourly sticky dominate side for BJ day ("" | long | short)
    bj01_day_side: str = ""
    bj01_day_side_day: str = ""
    # A hourly: "YYYY-MM-DD:H" keys where new longs are blocked
    bj01_long_cool_hours: list[str] = field(default_factory=list)
    # Cross-day carry-1h: BJ day key + first-hour open ms + insts armed at roll.
    bj_carry_day: str = ""
    bj_carry_hour_ms: int = 0
    bj_carry_insts: list[str] = field(default_factory=list)


def _parse_min_list_age_days(r: dict[str, Any], min_age: dict[str, Any]) -> float:
    """Recommend: min_list_age.days / min_list_age_days; enabled=false 鈫?0."""
    try:
        if "enabled" in min_age and not bool(min_age["enabled"]):
            return 0.0
        if min_age.get("days") is not None:
            d = float(min_age["days"])
        elif r.get("min_list_age_days") is not None:
            d = float(r["min_list_age_days"])
        else:
            lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
            d = float(lc.get("min_list_age_days") or 0)
        return max(0.0, d)
    except Exception:
        return 0.0


def _parse_tp_sl_limit_ord(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> bool:
    """True = limit at trigger; False = market (-1). Default limit."""
    try:
        if "limit_ord" in tp_sl_ex:
            return bool(tp_sl_ex["limit_ord"])
        mode = str(tp_sl_ex.get("mode") or "").strip().lower()
        if mode in {"limit", "闄愪环"}:
            return True
        if mode in {"market", "甯備环"}:
            return False
        if r.get("tp_sl_limit_ord") is not None:
            return bool(r["tp_sl_limit_ord"])
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_sl_limit_ord") is not None:
            return bool(lc["tp_sl_limit_ord"])
    except Exception:
        pass
    return True


def _parse_tp_sl_trigger_chase(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> bool:
    """Legacy chase TP trigger toward last. Default off (direct TP limits)."""
    try:
        if "chase" in tp_sl_ex:
            return bool(tp_sl_ex["chase"])
        if "trigger_chase" in tp_sl_ex:
            return bool(tp_sl_ex["trigger_chase"])
        if r.get("tp_sl_trigger_chase") is not None:
            return bool(r["tp_sl_trigger_chase"])
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_sl_trigger_chase") is not None:
            return bool(lc["tp_sl_trigger_chase"])
    except Exception:
        pass
    return False


def _parse_sl_soft_market(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> bool:
    """Legacy software SL. Default off 鈥?use exchange SL trigger + market fill."""
    try:
        if "sl_soft_market" in tp_sl_ex:
            return bool(tp_sl_ex["sl_soft_market"])
        if "soft_sl" in tp_sl_ex:
            return bool(tp_sl_ex["soft_sl"])
        if r.get("sl_soft_market") is not None:
            return bool(r["sl_soft_market"])
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("sl_soft_market") is not None:
            return bool(lc["sl_soft_market"])
    except Exception:
        pass
    return False


def _parse_tp_limit_stagger_ticks(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> int:
    """Ticks between account TP limit prices; 0 disables. Default 0."""
    try:
        if tp_sl_ex.get("stagger_ticks") is not None:
            return max(0, int(float(tp_sl_ex["stagger_ticks"])))
        if r.get("tp_limit_stagger_ticks") is not None:
            return max(0, int(float(r["tp_limit_stagger_ticks"])))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_limit_stagger_ticks") is not None:
            return max(0, int(float(lc["tp_limit_stagger_ticks"])))
    except Exception:
        pass
    return 0


def _parse_tp_limit_stagger_slot(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> int:
    """Explicit slot (>=0) or -1 = auto from accounts/*.env order."""
    try:
        if tp_sl_ex.get("stagger_slot") is not None:
            return int(float(tp_sl_ex["stagger_slot"]))
        if r.get("tp_limit_stagger_slot") is not None:
            return int(float(r["tp_limit_stagger_slot"]))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_limit_stagger_slot") is not None:
            return int(float(lc["tp_limit_stagger_slot"]))
    except Exception:
        pass
    return -1


def _parse_tp_limit_split_n(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> int:
    """How many TP limit slices per leg across 卤band; 1 = single order."""
    try:
        if tp_sl_ex.get("split_n") is not None:
            return max(1, int(float(tp_sl_ex["split_n"])))
        if r.get("tp_limit_split_n") is not None:
            return max(1, int(float(r["tp_limit_split_n"])))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_limit_split_n") is not None:
            return max(1, int(float(lc["tp_limit_split_n"])))
    except Exception:
        pass
    return 1


def _parse_tp_limit_split_ticks(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> int:
    """Tick gap between same-account TP slices when band_pct=0."""
    try:
        if tp_sl_ex.get("split_ticks") is not None:
            return max(1, int(float(tp_sl_ex["split_ticks"])))
        if r.get("tp_limit_split_ticks") is not None:
            return max(1, int(float(r["tp_limit_split_ticks"])))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_limit_split_ticks") is not None:
            return max(1, int(float(lc["tp_limit_split_ticks"])))
    except Exception:
        pass
    return 1


def _parse_tp_limit_band_pct(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> float:
    """Half-band around tp_pct for limit ladder; 0 = exact tp%."""
    try:
        if tp_sl_ex.get("band_pct") is not None:
            return max(0.0, float(tp_sl_ex["band_pct"]))
        if r.get("tp_limit_band_pct") is not None:
            return max(0.0, float(r["tp_limit_band_pct"]))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_limit_band_pct") is not None:
            return max(0.0, float(lc["tp_limit_band_pct"]))
    except Exception:
        pass
    return 0.0


def _parse_tp_pullback_pct(r: dict[str, Any], tp_sl_ex: dict[str, Any]) -> float:
    """After-TP reentry pullback frac; 0=off."""
    try:
        if tp_sl_ex.get("pullback_pct") is not None:
            return max(0.0, float(tp_sl_ex["pullback_pct"]))
        if r.get("tp_pullback_pct") is not None:
            return max(0.0, float(r["tp_pullback_pct"]))
        lc = r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}
        if lc.get("tp_pullback_pct") is not None:
            return max(0.0, float(lc["tp_pullback_pct"]))
    except Exception:
        pass
    return 0.0


def _account_env_stems() -> list[str]:
    """Sorted account ids from accounts/*.env (skip _* / .*)."""
    try:
        acc_dir = app_root() / "accounts"
        if not acc_dir.is_dir():
            return []
        stems: list[str] = []
        for p in sorted(acc_dir.glob("*.env")):
            if p.name.startswith("_") or p.name.startswith("."):
                continue
            stem = p.stem.strip()
            if stem:
                stems.append(stem)
        return stems
    except Exception:
        return []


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
    min_age = r.get("min_list_age") or {}
    tp_sl_ex = r.get("tp_sl_exit") or {}
    sl_cool = r.get("sl_inst_cool") or {}
    consec = r.get("consec_sl") or {}
    melt = r.get("daily_loss_melt") or {}
    soft = r.get("daily_sl_soft") or {}
    trend = r.get("trend_dir") or {}
    lstreak = r.get("loss_day_streak") or {}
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
            # Explicit 0 ⇒ time-flat OFF (MAX_HOLD_OFF_SEC). Do not treat as omit.
            max_hold_sec = float(r["max_hold_h"]) * 3600.0
        else:
            max_hold_sec = float(LIVE_MAX_HOLD_DEFAULT_SEC)
    except Exception:
        max_hold_sec = float(LIVE_MAX_HOLD_DEFAULT_SEC)
    # Negative → OFF. Explicit 0 already OFF. Positive <1h allowed (no clamp-up).
    if max_hold_sec < 0:
        max_hold_sec = MAX_HOLD_OFF_SEC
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
    lc0 = r.get("live_cfg") or {}
    try:
        block_last = int(
            r["entry_block_last_sec"]
            if r.get("entry_block_last_sec") is not None
            else lc0.get("entry_block_last_sec")
            if lc0.get("entry_block_last_sec") is not None
            else g.get("entry_block_last_sec")
            if g.get("entry_block_last_sec") is not None
            else 0
        )
    except Exception:
        block_last = 0
    if block_last < 0:
        block_last = 0
    if block_last >= 3600:
        block_last = 3599
    require_live_last = False
    if "entry_block_last_require_live" in r:
        require_live_last = bool(r.get("entry_block_last_require_live"))
    elif "entry_block_last_require_live" in lc0:
        require_live_last = bool(lc0.get("entry_block_last_require_live"))
    elif "entry_block_last_require_live" in g:
        require_live_last = bool(g.get("entry_block_last_require_live"))
    if "walk_down_fill" in g:
        walk_down = bool(g.get("walk_down_fill"))
    elif "enabled" in walk:
        walk_down = bool(walk["enabled"])
    else:
        walk_down = bool(r.get("walk_down_fill", False))
    if "board_displace_filter" in g:
        displace = bool(g.get("board_displace_filter"))
    elif "board_displace_filter" in r:
        displace = bool(r.get("board_displace_filter"))
    elif "enabled" in (r.get("board_displace") or {}):
        displace = bool((r.get("board_displace") or {}).get("enabled"))
    else:
        displace = False
    bdisp = r.get("board_displace") or {}
    bfreeze = r.get("board_freeze") or {}
    if "board_freeze_hour" in g:
        freeze_hour = bool(g.get("board_freeze_hour"))
    elif "board_freeze_hour" in r:
        freeze_hour = bool(r.get("board_freeze_hour"))
    elif "board_freeze_hour" in (r.get("live_cfg") or {}):
        freeze_hour = bool((r.get("live_cfg") or {}).get("board_freeze_hour"))
    elif "enabled" in bfreeze:
        freeze_hour = bool(bfreeze.get("enabled"))
    else:
        freeze_hour = False
    def _bool_rank_1h(src: dict) -> bool | None:
        if "board_rank_1h" in src:
            v = src.get("board_rank_1h")
            if isinstance(v, dict):
                return bool(v.get("enabled"))
            return bool(v)
        if "board_rank_open24_1h" in src:  # legacy alias
            return bool(src.get("board_rank_open24_1h"))
        return None

    rank_1h = _bool_rank_1h(g)
    if rank_1h is None:
        rank_1h = _bool_rank_1h(r)
    if rank_1h is None:
        rank_1h = _bool_rank_1h(r.get("live_cfg") or {})
    if rank_1h is None:
        # F anytime / hour-freeze: then-liquidity Top250 = BT board_open_nh
        # (1H quote-vol), not ticker volCcy24h. Explicit false still allowed.
        rank_1h = bool(freeze_hour) or bool(anytime)
    fbook = r.get("fullbook_loss") or {}
    try:
        displace_sec = float(
            bdisp.get("block_sec")
            if bdisp.get("block_sec") is not None
            else g.get("board_displace_block_sec")
            if g.get("board_displace_block_sec") is not None
            else r.get("board_displace_block_sec", 3600.0)
        )
    except Exception:
        displace_sec = 3600.0
    if displace_sec < 0:
        displace_sec = 0.0
    try:
        fbook_frac = float(
            fbook.get("frac")
            if fbook.get("frac") is not None
            else r.get("fullbook_loss_frac", 0.75)
        )
    except Exception:
        fbook_frac = 0.75
    if fbook_frac <= 0:
        fbook_frac = 0.75
    if fbook_frac > 1.0:
        fbook_frac = 1.0
    fbook_on = bool(fbook["enabled"]) if "enabled" in fbook else bool(
        r.get("fullbook_loss_enabled", False)
    )
    fbook_flat = bool(fbook["flat"]) if "flat" in fbook else bool(
        r.get("fullbook_loss_flat", True)
    )
    try:
        fbook_hold = float(
            fbook.get("hold_sec")
            if fbook.get("hold_sec") is not None
            else r.get("fullbook_loss_hold_sec", 3600.0)
        )
    except Exception:
        fbook_hold = 3600.0
    if fbook_hold < 0:
        fbook_hold = 0.0
    stack = r.get("stack") if isinstance(r.get("stack"), dict) else {}
    lc_stack = {**stack, **(r.get("live_cfg") if isinstance(r.get("live_cfg"), dict) else {}), **r}

    def _f(key: str, default: float = 0.0) -> float:
        try:
            if key in lc_stack and lc_stack.get(key) is not None:
                return float(lc_stack.get(key))
        except Exception:
            pass
        return float(default)

    def _i(key: str, default: int = 0) -> int:
        try:
            if key in lc_stack and lc_stack.get(key) is not None:
                return int(lc_stack.get(key))
        except Exception:
            pass
        return int(default)

    def _b(key: str, default: bool = False) -> bool:
        if key in lc_stack:
            return bool(lc_stack.get(key))
        return bool(default)

    day_flow_mode = str(
        lc_stack.get("day_flow_mode") or "off"
    ).strip().lower() or "off"
    day_flow_btc_thr = max(0.0, _f("day_flow_btc_thr", 0.0))
    trail_arm = max(0.0, _f("trail_arm", 0.0))
    trail_gap = max(0.0, _f("trail_gap", 0.005))
    trail_min_dist = max(0.0, _f("trail_min_dist", 0.0))
    trail_cool_h = max(0.0, _f("trail_cool_h", 0.0))
    # Fast trail path default on when trailing is enabled
    _trail_fast_default = 1.0 if trail_arm > 0 else 0.0
    trail_fast_sec = max(0.0, _f("trail_fast_sec", _trail_fast_default))
    board_rank_h = max(1, _i("board_rank_h", 24))
    daily_sl_cap = max(0, _i("daily_sl_cap", 0))
    daily_sl_flat = _b("daily_sl_flat", False)
    major_reclaim = _b("major_reclaim_day_open", False)
    flat_short_major = _b("flat_short_on_major_up", False)
    major_sticky = _b("major_up_sticky_day", False)
    skip_major_up = max(0.0, _f("skip_major_up", 0.0))
    flat_bj_open = _b("flat_all_bj_open", False)
    # flip/trail stacks need 1H open/open-Nh board (BT parity)
    if day_flow_mode not in {"", "off", "0", "false", "none"} or trail_arm > 0 or board_rank_h != 24:
        rank_1h = True
    cfg = LiveBoardConfig(
        bj_hours=tuple(int(h) for h in hours),
        top_n=int(r.get("top_n") or 5),
        lever=float(r.get("lever") or 2.0),
        sl_pct=float(r.get("sl") or 0.10),
        # 无固定止盈：缺省 NO_FIXED_TP_PCT；有 trail 时 _apply_trail_only_exits 强制 0
        tp_pct=float(
            r["tp"]
            if r.get("tp") is not None
            else r.get("tp_pct")
            if r.get("tp_pct") is not None
            else NO_FIXED_TP_PCT
        ),
        anytime_board=anytime,
        max_slots=max_slots,
        max_hold_sec=max_hold_sec,
        entry_window_sec=entry_win,
        no_entry_window=no_win,
        entry_block_last_sec=block_last,
        entry_block_last_require_live=require_live_last,
        min_disp=float(g.get("min_disp") or 0.08),
        min_vol=float(g.get("min_vol") or 2e6),
        min_abs_ret=float(g.get("min_abs_ret") or 0.05),
        max_abs_ret=(
            float(g["max_abs_ret"])
            if g.get("max_abs_ret") is not None
            else 0.30
        ),
        skip_dd_6h=max(
            0.0,
            float(
                g.get("skip_dd_6h")
                if g.get("skip_dd_6h") is not None
                else lc_stack.get("skip_dd_6h")
                if lc_stack.get("skip_dd_6h") is not None
                else 0.0
            ),
        ),
        skip_dd_6h_long=(
            None
            if (
                g.get("skip_dd_6h_long") is None
                and lc_stack.get("skip_dd_6h_long") is None
                and r.get("skip_dd_6h_long") is None
            )
            else max(
                0.0,
                float(
                    g.get("skip_dd_6h_long")
                    if g.get("skip_dd_6h_long") is not None
                    else lc_stack.get("skip_dd_6h_long")
                    if lc_stack.get("skip_dd_6h_long") is not None
                    else r.get("skip_dd_6h_long")
                ),
            )
        ),
        entry_prior_2h_trend=_b("entry_prior_2h_trend", False),
        entry_btc_lag_skip=max(0.0, _f("entry_btc_lag_skip", 0.0)),
        entry_btc_lag_min=max(1, _i("entry_btc_lag_min", 5)),
        entry_btc_lag_long_only=_b("entry_btc_lag_long_only", False),
        entry_skip_prior1h_ext=max(0.0, _f("entry_skip_prior1h_ext", 0.0)),
        entry_skip_prior1h_ext_short_only=_b("entry_skip_prior1h_ext_short_only", False),
        skip_btc_up=bool(g.get("skip_btc_up", False)),
        require_top_n_all_abs=bool(
            g.get("require_top_n_all_abs")
            if g.get("require_top_n_all_abs") is not None
            else r.get("require_top_n_all_abs", False)
        ),
        seed_equity=float(r.get("seed_equity") or r.get("equity0") or 500.0),
        max_margin_usdt=max_mgn,
        poll_sec=float(r.get("poll_sec") or 30.0),
        entry_refill_wait_sec=(
            None
            if "entry_refill_wait_sec" not in r
            and "entry_refill_wait_sec" not in lc_stack
            else float(
                lc_stack.get("entry_refill_wait_sec")
                if lc_stack.get("entry_refill_wait_sec") is not None
                else r.get("entry_refill_wait_sec")
            )
        ),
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
        sl_cool_bj_day=_b("sl_cool_bj_day", False),
        daily_reset_cool=_b("daily_reset_cool", False),
        consec_sl_enabled=bool(consec["enabled"])
        if "enabled" in consec
        else bool(r.get("consec_sl_enabled", True)),
        consec_sl_cap=int(
            consec.get("cap")
            if consec.get("cap") is not None
            else r.get("consec_sl_cap", 3)
        ),
        consec_sl_cool_sec=float(
            consec.get("cool_sec")
            if consec.get("cool_sec") is not None
            else float(r.get("consec_sl_cool_h", 12) or 12) * 3600.0
        ),
        consec_sl_flat=bool(consec["flat"])
        if "flat" in consec
        else bool(r.get("consec_sl_flat", True)),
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
        else bool(r.get("funding_hedge_enabled", False)),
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
        min_list_age_days=_parse_min_list_age_days(r, min_age),
        tp_sl_limit_ord=_parse_tp_sl_limit_ord(r, tp_sl_ex),
        tp_sl_trigger_chase=_parse_tp_sl_trigger_chase(r, tp_sl_ex),
        sl_soft_market=_parse_sl_soft_market(r, tp_sl_ex),
        tp_limit_stagger_ticks=_parse_tp_limit_stagger_ticks(r, tp_sl_ex),
        tp_limit_stagger_slot=_parse_tp_limit_stagger_slot(r, tp_sl_ex),
        tp_limit_split_n=_parse_tp_limit_split_n(r, tp_sl_ex),
        tp_limit_split_ticks=_parse_tp_limit_split_ticks(r, tp_sl_ex),
        tp_limit_band_pct=_parse_tp_limit_band_pct(r, tp_sl_ex),
        tp_pullback_pct=_parse_tp_pullback_pct(r, tp_sl_ex),
        walk_down_fill=walk_down,
        board_displace_filter=displace,
        board_displace_block_sec=displace_sec,
        board_freeze_hour=freeze_hour,
        board_rank_1h=rank_1h,
        board_rank_h=board_rank_h,
        day_flow_mode=day_flow_mode,
        day_flow_btc_thr=day_flow_btc_thr,
        trail_arm=trail_arm,
        trail_gap=trail_gap,
        trail_min_dist=trail_min_dist,
        trail_cool_h=trail_cool_h,
        trail_fast_sec=trail_fast_sec,
        daily_sl_cap=daily_sl_cap,
        daily_sl_flat=daily_sl_flat,
        major_reclaim_day_open=major_reclaim,
        flat_short_on_major_up=flat_short_major,
        major_up_sticky_day=major_sticky,
        skip_major_up=skip_major_up,
        skip_major_mode=str(
            lc_stack.get("skip_major_mode")
            or r.get("skip_major_mode")
            or "both"
        ).strip().lower()
        or "both",
        major_up_flip_long=_b("major_up_flip_long", False),
        major_up_policy=str(
            lc_stack.get("major_up_policy")
            or r.get("major_up_policy")
            or ""
        ).strip().lower(),
        major_up_short_gainers=_b("major_up_short_gainers", False),
        major_up_long_gainers=_b("major_up_long_gainers", False),
        major_up_long_losers=_b("major_up_long_losers", False),
        major_up_thr_no_entry=_b("major_up_thr_no_entry", False),
        major_flip_long_min_btc=max(0.0, _f("major_flip_long_min_btc", 0.0)),
        flat_all_bj_open=flat_bj_open,
        flat_loss_bj_open=_b("flat_loss_bj_open", False),
        flat_bj_carry_1h=_b("flat_bj_carry_1h", False),
        majors_ref="both",  # avg/btc removed; ignore recommend override
        day_flow_btc_thr_short=max(0.0, _f("day_flow_btc_thr_short", 0.0)),
        day_pnl_regime=_b("day_pnl_regime", False),
        day_regime_anchor=str(
            lc_stack.get("day_regime_anchor")
            or r.get("day_regime_anchor")
            or "majors_align"
        ),
        day_regime_tight_block_entry=_b("day_regime_tight_block_entry", False),
        day_regime_red_thr=max(0.0, _f("day_regime_red_thr", 0.0)),
        day_regime_recover_thr=max(0.0, _f("day_regime_recover_thr", 0.0)),
        day_loose_thr_mult=max(1.0, _f("day_loose_thr_mult", 1.0)),
        trail_wide_if_acct_green=_b("trail_wide_if_acct_green", False),
        sl_sibling_flat=_b("sl_sibling_flat", False),
        wave_probe=_b("wave_probe", False),
        skip_board_head=max(0, _i("skip_board_head", 0)),
        bj01_rev_entry=_b("bj01_rev_entry", False),
        bj01_entry_hours=tuple(
            int(h) % 24
            for h in (
                lc_stack.get("bj01_entry_hours")
                or r.get("bj01_entry_hours")
                or (0, 1)
            )
            if h is not None
        )
        or (0, 1),
        bj01_wave_n=max(1, _i("bj01_wave_n", 3)),
        bj01_new_per_wave=max(0, _i("bj01_new_per_wave", 0)),
        fixed_slot_frac=max(0.0, _f("fixed_slot_frac", 0.0)),
        risk_sleeve_frac=max(0.0, min(1.0, _f("risk_sleeve_frac", 0.0))),
        risk_sleeve_seed=max(0.0, _f("risk_sleeve_seed", 0.0)),
        bj01_dom_amp_ratio=max(1.0, _f("bj01_dom_amp_ratio", 1.0)),
        bj01_skip_h1_after_h0_long_div=_b(
            "bj01_skip_h1_after_h0_long_div", False
        ),
        bj01_skip_head_long_only=_b("bj01_skip_head_long_only", False),
        bj01_min_abs_ret=max(
            0.0,
            _f(
                "bj01_min_abs_ret",
                float((r.get("gates") or {}).get("min_abs_ret") or 0.02),
            ),
        ),
        bj01_ticker_24h_min_abs=max(0.0, _f("bj01_ticker_24h_min_abs", 0.0)),
        bj01_long_max_abs_ret=max(0.0, _f("bj01_long_max_abs_ret", 0.0)),
        bj01_mix_policy=(
            str(lc_stack.get("bj01_mix_policy") or "").strip().lower()
            if str(lc_stack.get("bj01_mix_policy") or "").strip().lower()
            in {"no_long", "skip"}
            else ""
        ),
        bj01_turn_thr=max(0.0, _f("bj01_turn_thr", 0.0)),
        bj01_scan_n=max(1, _i("bj01_scan_n", 80)),
        bj01_pad_other=_b("bj01_pad_other", True),
        bj01_invert_entry=_b("bj01_invert_entry", False),
        bj01_thin_mode=str(
            lc_stack.get("bj01_thin_mode")
            if "bj01_thin_mode" in lc_stack
            else r.get("bj01_thin_mode")
            or ""
        )
        .strip()
        .lower(),
        bj01_thin_vol_pct=min(0.95, max(0.05, _f("bj01_thin_vol_pct", 0.5))),
        bj01_mild_ar=max(0.0, _f("bj01_mild_ar", 0.10)),
        bj01_thin_size_mult=min(1.0, max(0.05, _f("bj01_thin_size_mult", 0.5))),
        bj01_day_side_sticky=_b("bj01_day_side_sticky", False),
        bj01_thin_skip_when_unreliable=_b("bj01_thin_skip_when_unreliable", False),
        bj01_next_hour_cool_after_long_wash=_b(
            "bj01_next_hour_cool_after_long_wash", False
        ),
        peak_stall_min=max(0.0, _f("peak_stall_min", 0.0)),
        peak_stall_cap=max(0.0, _f("peak_stall_cap", 0.01)),
        shallow_mae_thr=max(0.0, _f("shallow_mae_thr", 0.0)),
        shallow_mae_peak_cap=max(0.0, _f("shallow_mae_peak_cap", 0.01)),
        shallow_mae_long_only=_b("shallow_mae_long_only", False),
        soft_peak_mae_thr=max(0.0, _f("soft_peak_mae_thr", 0.0)),
        soft_peak_mae_lo=max(0.0, _f("soft_peak_mae_lo", 0.01)),
        soft_peak_mae_hi=max(0.0, _f("soft_peak_mae_hi", 0.02)),
        soft_peak_mae_long_only=_b("soft_peak_mae_long_only", True),
        ct_shape_min=max(0.0, _f("ct_shape_min", 0.0)),
        ct_shape_peak_cap=max(0.0, _f("ct_shape_peak_cap", 0.01)),
        ct_shape_stuck_rc=max(0.0, _f("ct_shape_stuck_rc", 0.01)),
        ct_shape_close_rc=max(0.0, _f("ct_shape_close_rc", 0.03)),
        ct_shape_min_mae=max(0.0, _f("ct_shape_min_mae", 0.03)),
        ct_shape_win_down=max(0, _i("ct_shape_win_down", 15)),
        ct_shape_win_net=max(0.0, _f("ct_shape_win_net", 0.01)),
        ct_shape_net_last=max(0.0, _f("ct_shape_net_last", 0.0)),
        ct_shape_max_bounce=max(0.0, _f("ct_shape_max_bounce", 0.0)),
        ct_shape_no_touch=_b("ct_shape_no_touch", False),
        ct_shape_max_hold_min=max(0.0, _f("ct_shape_max_hold_min", 0.0)),
        ct_shape_min_hold_min=max(0.0, _f("ct_shape_min_hold_min", 0.0)),
        ct_shape_min_peak=max(0.0, _f("ct_shape_min_peak", 0.0)),
        ct_shape_long_only=_b("ct_shape_long_only", True),
        vh_exit=_b("vh_exit", False),
        park4_exit=_b("park4_exit", False),
        fade3_exit=_b("fade3_exit", False),
        act10_exit=_b("act10_exit", False),
        wif_exit=_b("wif_exit", False),
        aave_exit=_b("aave_exit", False),
        pnut_exit=_b("pnut_exit", False),
        fart_exit=_b("fart_exit", False),
        bera_exit=_b("bera_exit", False),
        cap_exit=_b("cap_exit", False),
        dood_exit=_b("dood_exit", False),
        aixbt_exit=_b("aixbt_exit", False),
        max_board_pick_rank=max(0, _i("max_board_pick_rank", 0)),
        skip_short_prior1h_against=_b("skip_short_prior1h_against", False),
        long_require_rank_h=max(0, _i("long_require_rank_h", 0)),
        long_require_top_n=max(1, _i("long_require_top_n", 5)),
        dom_amp_ratio=max(1.0, _f("dom_amp_ratio", 1.0)),
        dom_count_margin=max(0, _i("dom_count_margin", 0)),
        dom_bidirectional=_b("dom_bidirectional", False),
        max_new_per_poll=max(0, _i("max_new_per_poll", 0)),
        max_new_at_open=max(0, _i("max_new_at_open", 0)),
        defer_board_head=_b("defer_board_head", False),
        day_green_trail_arm=max(0.0, _f("day_green_trail_arm", 0.0)),
        day_green_trail_gap=max(0.0, _f("day_green_trail_gap", 0.0)),
        major_flat_min_btc=max(0.0, _f("major_flat_min_btc", 0.0)),
        major_flat_only_if_flow_long=_b("major_flat_only_if_flow_long", False),
        major_flat_short_cool_h=max(0.0, _f("major_flat_short_cool_h", 0.0)),
        short_sl_board_cool_bj_day=_b("short_sl_board_cool_bj_day", False),
        hedge_flip_free_slots=max(0, _i("hedge_flip_free_slots", 0)),
        div_exit_thr=max(0.0, _f("div_exit_thr", 0.0)),
        div_entry_thr=max(0.0, _f("div_entry_thr", 0.0)),
        div_entry_max_lead=max(0.0, _f("div_entry_max_lead", 0.0)),
        div_exit_min_btc=max(0.0, _f("div_exit_min_btc", 0.0)),
        div_exit_min_hold_sec=max(0.0, _f("div_exit_min_hold_sec", 0.0)),
        div_cool_h=max(0.0, _f("div_cool_h", 0.0)),
        div_exit_keep_profit=_b("div_exit_keep_profit", True),
        div_lookback_h=max(0.0, _f("div_lookback_h", 2.0)),
        div_keep_when_loose=_b("div_keep_when_loose", False),
        book_id=str(r.get("book") or r.get("book_id") or "").strip(),
        account_id=str(
            r.get("account_id")
            or os.getenv("BOARD_ACCOUNT_ID")
            or ""
        ).strip(),
        daily_loss_enabled=bool(melt["enabled"])
        if "enabled" in melt
        else bool(r.get("daily_loss_enabled", False)),
        daily_loss_frac=float(
            melt.get("frac")
            if melt.get("frac") is not None
            else r.get("daily_loss_frac", 0.0)
        ),
        daily_loss_cross_day=bool(melt["cross_day"])
        if "cross_day" in melt
        else bool(r.get("daily_loss_cross_day", True)),
        daily_sl_soft_enabled=bool(soft["enabled"])
        if "enabled" in soft
        else bool(r.get("daily_sl_soft_enabled", False)),
        daily_sl_soft_cap=int(
            soft.get("cap")
            if soft.get("cap") is not None
            else r.get("daily_sl_soft_cap", 0)
        ),
        daily_sl_soft_mult=float(
            soft.get("mult")
            if soft.get("mult") is not None
            else r.get("daily_sl_soft_mult", 0.5)
        ),
        trend_dir_enabled=bool(trend["enabled"])
        if "enabled" in trend
        else bool(r.get("trend_dir_enabled", False)),
        trend_inst=str(
            trend.get("inst") or r.get("trend_inst") or "BTC-USDT-SWAP"
        ),
        trend_ma_fast=int(
            trend.get("ma_fast")
            if trend.get("ma_fast") is not None
            else r.get("trend_ma_fast", 50)
        ),
        trend_ma_slow=int(
            trend.get("ma_slow")
            if trend.get("ma_slow") is not None
            else r.get("trend_ma_slow", 200)
        ),
        trend_regime_rule=str(
            trend.get("rule") or r.get("trend_regime_rule") or "stack"
        ),
        trend_bull_mode=str(
            trend.get("bull_mode") or r.get("trend_bull_mode") or "long"
        ),
        loss_day_streak_enabled=bool(lstreak["enabled"])
        if "enabled" in lstreak
        else bool(r.get("loss_day_streak_enabled", False)),
        loss_day_streak_cap=int(
            lstreak.get("cap")
            if lstreak.get("cap") is not None
            else r.get("loss_day_streak_cap", 0)
        ),
        loss_day_streak_flat=bool(lstreak["flat"])
        if "flat" in lstreak
        else bool(r.get("loss_day_streak_flat", False)),
        fullbook_loss_enabled=fbook_on,
        fullbook_loss_frac=fbook_frac,
        fullbook_loss_flat=fbook_flat,
        fullbook_loss_hold_sec=fbook_hold,
        recommend_path=str(r.get("_recommend_path") or ""),
    )
    live = r.get("live_cfg") or {}
    if "require_hedge" in live:
        cfg.require_hedge = bool(live["require_hedge"])
    elif "require_hedge" in r:
        cfg.require_hedge = bool(r["require_hedge"])
    if live.get("td_mode"):
        cfg.td_mode = str(live["td_mode"])
    elif r.get("td_mode"):
        cfg.td_mode = str(r["td_mode"])
    for k, v in overrides.items():
        if hasattr(cfg, k) and v is not None:
            setattr(cfg, k, v)
    if bool(cfg.anytime_board):
        cfg.bj_hours = tuple(range(24))
    if bool(cfg.no_entry_window):
        cfg.entry_window_sec = max(int(cfg.entry_window_sec or 0), 3600)
    try:
        bl = int(cfg.entry_block_last_sec or 0)
    except Exception:
        bl = 0
    if bl < 0:
        bl = 0
    if bl >= 3600:
        bl = 3599
    cfg.entry_block_last_sec = bl
    if int(cfg.max_slots) < 1:
        cfg.max_slots = 1
    if not bool(cfg.daily_loss_enabled):
        cfg.daily_loss_frac = 0.0
    elif float(cfg.daily_loss_frac or 0) <= 0:
        cfg.daily_loss_frac = 0.17
    _apply_trail_only_exits(cfg)
    _apply_major_up_policy(cfg)
    return cfg


def _apply_trail_only_exits(cfg: LiveBoardConfig) -> None:
    """When trail is armed, fixed TP% is OFF by design (not a config omission)."""
    if float(cfg.trail_arm or 0) > 0:
        cfg.tp_pct = NO_FIXED_TP_PCT


def _apply_major_up_policy(cfg: LiveBoardConfig) -> None:
    """Resolve exclusive f_major_up kind; sync legacy bools to match (no stack)."""
    from .f_major_up import resolve_major_up_policy

    pol = resolve_major_up_policy(
        major_up_policy=str(getattr(cfg, "major_up_policy", "") or ""),
        major_up_short_gainers=bool(getattr(cfg, "major_up_short_gainers", False)),
        major_up_long_gainers=bool(getattr(cfg, "major_up_long_gainers", False)),
        major_up_long_losers=bool(getattr(cfg, "major_up_long_losers", False)),
        major_up_thr_no_entry=bool(getattr(cfg, "major_up_thr_no_entry", False)),
    )
    cfg.major_up_policy = pol.kind
    cfg.major_up_short_gainers = pol.kind == "ugs"
    cfg.major_up_long_gainers = pol.kind in {"ugl", "ugl_dom"}
    cfg.major_up_long_losers = pol.kind == "ull"
    cfg.major_up_thr_no_entry = bool(pol.thr_no_entry)
    if pol.force_flip_long_off:
        cfg.major_up_flip_long = False
    if pol.flat_short_on_major_up is not None:
        cfg.flat_short_on_major_up = bool(pol.flat_short_on_major_up)


# inst|YYYY-MM-DD|bj1m -> first 1m open. Shared by every account in this process.
_BJ_DAY_OPEN_MEM: dict[str, float] = {}
_BJ_DAY_OPEN_LOCK = threading.Lock()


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
        self._list_times_cache: Optional[dict[str, int]] = None
        self._list_times_mtime: float = -1.0
        self._list_times_fetched_at: float = 0.0
        # Per-account env (multi runner); falls back to process os.environ
        self._env_overrides: dict[str, str] = {}
        self._in_pos_sync: bool = False
        self._deferred_consec_flat: bool = False
        self._deferred_consec_side: str = ""
        self._consec_flat_side: str = ""
        self._state_file_missing: bool = False
        self._trend_closes: list[tuple[str, float]] = []
        self._trend_closes_ts: float = 0.0
        self._trend_closes_inst: str = ""
        self._regime_ok: bool = False
        self._trend_bg_started: bool = False
        # Displace: hour-open / prev-hour baseline; block refill up to block_sec.
        self._board_hour_key: str = ""
        self._board_hour_anchor: dict[str, Any] | None = None
        self._board_hour_final: dict[str, Any] | None = None
        self._board_prev_hour: dict[str, Any] | None = None
        self._displace_block_since: dict[str, float] = {}
        # Hour-open rank freeze (rets/vols); px stays live each poll
        self._rank_freeze_key: str = ""
        self._rank_freeze: dict[str, Any] | None = None
        # t59/stage bake for the *upcoming* hour — not installed as current until :00
        # (current hour still needs its own sticky freeze for mid-hour polls).
        self._rank_freeze_next_key: str = ""
        self._rank_freeze_next: dict[str, Any] | None = None
        # Sticky first ticker freeze this hour (kept after 1H replaces entry freeze)
        self._rank_freeze_ticker: dict[str, Any] | None = None
        # Last-seen ticker last — fill holes so freeze opens aren't blocked by a flaky poll
        self._px_last: dict[str, float] = {}
        self._closed_1m_flight: dict = {}
        self._closed_1m_flight_lock = threading.Lock()
        self._major_flat_prepared: dict | None = None
        self._major_flat_preparing_hour: int = 0
        self._major_flat_prepare_done = threading.Event()
        self._major_flat_prepare_done.set()
        # Startup must warmup whenever hour freeze is on (ticker or 1H).
        self._entries_armed: bool = not bool(self.cfg.board_freeze_hour)
        self._1h_prewarm_stop = threading.Event()
        self._1h_prewarm_thread: threading.Thread | None = None
        # Last price of the previous hour (ticker ts still in second 59). Key = upcoming hour open ms.
        self._hour_end_px_lock = threading.Lock()
        self._hour_end_px: dict[int, dict[str, float]] = {}
        self._hour_end_stop = threading.Event()
        self._hour_end_thread: threading.Thread | None = None
        # Hour-open account snapshot (balance, positions, instrument meta), taken
        # before the freeze so the entry tick can place without those HTTP calls.
        self._entry_prep_lock = threading.Lock()
        self._entry_prep_run = threading.Lock()
        self._entry_prep_hour: str = ""
        self._entry_prep_mono: float = 0.0
        self._entry_prep_eq: float = 0.0
        self._entry_prep_avail: float = -1.0
        # Pre-hour BTC-lag: lookback 1m closes fetched before the hour, numerator
        # is the boundary ticker (t59/h00). The entry tick only reads this map.
        self._blag_lock = threading.Lock()
        self._blag_hour_ts: int = 0
        self._blag_lookback: dict[str, float] = {}
        self._blag_pre: dict[str, Any] | None = None
        self._blag_force_hour_ts: int = 0
        # Pre-hour thin: 1H tails in memory, skip_mild_thin finished when the
        # boundary ticker lands (before the entry tick).
        self._thin_lock = threading.Lock()
        self._thin_1h_hour: int = 0
        self._thin_1h_rows: dict[str, list] = {}
        self._thin_open_hour: int = 0
        self._thin_open_px: dict[str, float] = {}
        self._thin_pre: dict[str, Any] | None = None
        self._thin_pre_running: bool = False
        # hour_ts → thin prep finished without a usable freeze (sparse / no stage).
        # wait_preinstall uses this to stop spinning so the next hour can recover.
        self._thin_pre_fail_ts: int = 0
        # Background div_entry overlay after names are packed (separate from thin pack).
        self._thin_div_running: bool = False
        # Pre-warm 1m/1H tips for div_entry (thin preload lead + late first div).
        self._div_warm_ready_ts: int = 0
        self._div_warm_lock = threading.Lock()
        # First (delayed) div_entry_pre outcome per hour_ts — t59 names × this
        # skip/kept (earlier K); no second HTTP filter (user 2026-10-11).
        self._div_entry_first: dict[int, dict[str, Any]] = {}
        self._div_entry_first_lock = threading.Lock()
        self._div_entry_prestage_kicked: set[int] = set()
        self._pool_mem_only: int = 0
        self._pool_mem_miss: int = 0
        self._pool_mem_tick: bool = False
        self._disk_hold_for_order: bool = False
        # Disk and housekeeping that must not run until after this tick's orders.
        self._after_order: list[Callable[[], None]] = []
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

    def _list_times(self) -> dict[str, int]:
        """instId → listTime ms. Reload when universe cache mtime changes."""
        if float(self.cfg.min_list_age_days or 0) <= 0:
            return {}
        from .history import load_inst_list_times, universe_cache_path
        from .paths import resource_path

        path = universe_cache_path()
        if not path.exists():
            alt = resource_path("runs", "universe_all_usdt_swap.json")
            if alt.exists():
                path = alt
        try:
            mtime = path.stat().st_mtime if path.exists() else -1.0
        except Exception:
            mtime = -1.0
        if self._list_times_cache is not None and mtime == self._list_times_mtime:
            return self._list_times_cache
        out = load_inst_list_times(path=path) if path.exists() else {}
        if not out:
            out = self._refresh_list_times_from_instruments()
        self._list_times_cache = out
        self._list_times_mtime = mtime
        if out:
            log.info(
                "min_list_age=%.0fd listTimes n=%d",
                float(self.cfg.min_list_age_days or 0),
                len(out),
            )
        return out

    def _refresh_list_times_from_instruments(self) -> dict[str, int]:
        """Force-pull OKX instruments and rebuild listTime map (writes universe cache)."""
        from .history import fetch_usdt_swap_instruments, universe_cache_path

        try:
            items = fetch_usdt_swap_instruments(write_cache=True)
            out = {
                str(it["instId"]): int(it.get("listTime") or 0)
                for it in items
                if int(it.get("listTime") or 0) > 0
            }
            path = universe_cache_path()
            try:
                mtime = path.stat().st_mtime if path.exists() else time.time()
            except Exception:
                mtime = time.time()
            self._list_times_cache = out
            self._list_times_mtime = float(mtime)
            self._list_times_fetched_at = time.time()
            log.info("listTime force-refreshed from instruments n=%d", len(out))
            return out
        except Exception as e:
            log.warning("listTime force refresh failed: %s", e)
            return dict(self._list_times_cache or {})

    def _ensure_list_times_before_entry(self, *, force: bool = False) -> dict[str, int]:
        """Before picking/opening: refresh instruments so new listings have listTime.

        force=True always hits the API (throttled to ≥60s unless cache empty).
        """
        if float(self.cfg.min_list_age_days or 0) <= 0:
            return {}
        now = time.time()
        cache = self._list_times_cache
        stale = (now - float(self._list_times_fetched_at or 0)) >= 60.0
        if force and (cache is None or not cache or stale):
            return self._refresh_list_times_from_instruments()
        if cache is None or not cache:
            return self._refresh_list_times_from_instruments()
        return self._list_times()

    def _inst_too_young(self, inst: str, now_ms: float | int | None = None) -> bool:
        from .history import inst_too_young

        if float(self.cfg.min_list_age_days or 0) <= 0:
            return False
        if now_ms is None:
            now_ms = time.time() * 1000.0
        times = self._ensure_list_times_before_entry(force=False)
        iid = str(inst)
        if int(times.get(iid) or 0) <= 0:
            # Missing listTime: force-pull once, then fail-closed (block) if still unknown.
            times = self._refresh_list_times_from_instruments()
            if int(times.get(iid) or 0) <= 0:
                log.warning(
                    "skip %s min_list_age: listTime unknown after instruments refresh",
                    iid,
                )
                return True
        return inst_too_young(
            iid,
            int(now_ms),
            min_list_age_days=float(self.cfg.min_list_age_days or 0),
            list_times=times,
        )

    def _state_path(self) -> Path:
        name = "live_board_crush_dry_state.json" if self.cfg.dry_run else "live_board_crush_state.json"
        return account_runs_dir(self.cfg.account_id) / name

    def _latest_path(self) -> Path:
        name = "live_board_crush_dry_latest.json" if self.cfg.dry_run else "live_board_crush_latest.json"
        return account_runs_dir(self.cfg.account_id) / name

    def _load_state(self) -> None:
        p = self._state_path()
        if not p.exists():
            self._state_file_missing = True
            return
        self._state_file_missing = False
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
                tp_pullback_anchor=dict(raw.get("tp_pullback_anchor") or {}),
                close_resolve_pending=dict(raw.get("close_resolve_pending") or {}),
                consec_sl_streak=int(raw.get("consec_sl_streak") or 0),
                consec_sl_cool_until=float(raw.get("consec_sl_cool_until") or 0),
                funding_hedges=dict(raw.get("funding_hedges") or {}),
                day_key=str(raw.get("day_key") or ""),
                day_start_eq=float(raw.get("day_start_eq") or 0),
                day_peak_eq=float(
                    raw.get("day_peak_eq")
                    if raw.get("day_peak_eq") is not None
                    else (raw.get("day_start_eq") or 0)
                ),
                day_melted=bool(raw.get("day_melted")),
                day_melt_unfreeze_n=int(raw.get("day_melt_unfreeze_n") or 0),
                day_sl_count=int(raw.get("day_sl_count") or 0),
                loss_day_streak=int(raw.get("loss_day_streak") or 0),
                day_end_eq_prev=float(raw.get("day_end_eq_prev") or 0),
                day_mark_eq=float(raw.get("day_mark_eq") or 0),
                last_regime=str(raw.get("last_regime") or ""),
                fullbook_loss_blocked=bool(raw.get("fullbook_loss_blocked")),
                fullbook_loss_since=float(raw.get("fullbook_loss_since") or 0),
                trail_cool_until={
                    str(k): float(v)
                    for k, v in dict(raw.get("trail_cool_until") or {}).items()
                    if v is not None
                },
                major_block_day=str(raw.get("major_block_day") or ""),
                btc_bj_day_open=float(raw.get("btc_bj_day_open") or 0),
                btc_bj_day_open_key=str(raw.get("btc_bj_day_open_key") or ""),
                eth_bj_day_open=float(raw.get("eth_bj_day_open") or 0),
                eth_bj_day_open_key=str(raw.get("eth_bj_day_open_key") or ""),
                sol_bj_day_open=float(raw.get("sol_bj_day_open") or 0),
                sol_bj_day_open_key=str(raw.get("sol_bj_day_open_key") or ""),
                hedge_flow_side=str(raw.get("hedge_flow_side") or ""),
                hedge_flow_day=str(raw.get("hedge_flow_day") or ""),
                day_regime_tight=bool(raw.get("day_regime_tight")),
                day_trail_wide=bool(raw.get("day_trail_wide")),
                wave_probe_block_hour={
                    str(k): int(v)
                    for k, v in dict(raw.get("wave_probe_block_hour") or {}).items()
                    if v is not None
                },
                short_sl_board_cool_day=str(raw.get("short_sl_board_cool_day") or ""),
                major_flat_short_cool_until=float(
                    raw.get("major_flat_short_cool_until") or 0
                ),
                fills_ok_after=float(raw.get("fills_ok_after") or 0),
                day_up_freeze_day=str(
                    raw.get("day_up_freeze_day") or raw.get("ugs_freeze_day") or ""
                ),
                day_up_freeze_mode=str(
                    raw.get("day_up_freeze_mode") or raw.get("ugs_freeze_mode") or ""
                ),
                day_up_freeze_rets={
                    str(k): float(v)
                    for k, v in dict(
                        raw.get("day_up_freeze_rets")
                        or raw.get("ugs_freeze_rets")
                        or {}
                    ).items()
                    if v is not None
                },
                day_up_freeze_vols={
                    str(k): float(v)
                    for k, v in dict(
                        raw.get("day_up_freeze_vols")
                        or raw.get("ugs_freeze_vols")
                        or {}
                    ).items()
                    if v is not None
                },
                day_up_dom_ok=str(raw.get("day_up_dom_ok") or ""),
                day_up_dom_hour=str(raw.get("day_up_dom_hour") or ""),
                thr_no_entry_day=str(raw.get("thr_no_entry_day") or ""),
                open_batch_hour=str(raw.get("open_batch_hour") or ""),
                bj01_waves_done=[
                    str(x)
                    for x in list(raw.get("bj01_waves_done") or [])
                    if str(x or "").strip()
                ],
                bj01_h0_long_div_days=[
                    str(x)
                    for x in list(raw.get("bj01_h0_long_div_days") or [])
                    if str(x or "").strip()
                ],
                bj01_day_side=str(raw.get("bj01_day_side") or ""),
                bj01_day_side_day=str(raw.get("bj01_day_side_day") or ""),
                bj01_long_cool_hours=[
                    str(x)
                    for x in list(raw.get("bj01_long_cool_hours") or [])
                    if str(x or "").strip()
                ],
                bj_carry_day=str(raw.get("bj_carry_day") or ""),
                bj_carry_hour_ms=int(raw.get("bj_carry_hour_ms") or 0),
                bj_carry_insts=[
                    str(x)
                    for x in list(raw.get("bj_carry_insts") or [])
                    if str(x or "").strip()
                ],
            )
            n_side = 0
            for leg in self.state.open_legs:
                if not isinstance(leg, dict):
                    continue
                if not str(leg.get("side") or "").strip():
                    leg["side"] = "short"
                    n_side += 1
                self._prime_trail_1m_cursor(leg)
            if n_side:
                log.warning(
                    "state migrate: set side=short on %d legs missing side", n_side
                )
        except Exception as e:
            # Fail closed: empty init would treat real positions as foreign and flatten
            raise RuntimeError(f"load state failed path={p}: {e}") from e

    def _save_state(self) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(self.state), ensure_ascii=False, indent=2)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
        self._state_file_missing = False

    def release_shared_fire(self) -> None:
        """Ready → send. Do not wait for peer accounts.

        User: 5号就绪不用等 — each account fires as soon as its size plan is
        ready (no fire Barrier).
        """
        if getattr(self, "_shared_fire_hit", False):
            return
        self._shared_fire_hit = True

    def adopt_inst_cache(self, src: dict[str, Any] | None) -> None:
        if not src:
            return
        self._inst_cache.update(src)

    def adopt_leader_entry_maps(self, leader: "LiveBoardCrushTrader") -> None:
        """Copy t59 blag/thin maps so peers skip live 1m at fire time."""
        if leader is None or leader is self:
            return
        try:
            with leader._blag_lock:
                pre = (
                    dict(leader._blag_pre)
                    if isinstance(leader._blag_pre, dict)
                    else None
                )
                look = dict(leader._blag_lookback or {})
                hts = int(leader._blag_hour_ts or 0)
                force = int(leader._blag_force_hour_ts or 0)
            with self._blag_lock:
                if pre is not None:
                    self._blag_pre = pre
                if look:
                    self._blag_lookback = look
                if hts > 0:
                    self._blag_hour_ts = hts
                if force > 0:
                    self._blag_force_hour_ts = force
        except Exception as e:
            log.warning(
                "adopt blag maps account=%s: %s",
                self.cfg.account_id or "default",
                e,
            )
        try:
            with leader._thin_lock:
                thin = (
                    dict(leader._thin_pre)
                    if isinstance(leader._thin_pre, dict)
                    else None
                )
                open_px = dict(leader._thin_open_px or {})
                open_h = int(leader._thin_open_hour or 0)
            with self._thin_lock:
                if thin is not None:
                    self._thin_pre = thin
                if open_px:
                    self._thin_open_px = open_px
                if open_h > 0:
                    self._thin_open_hour = open_h
        except Exception as e:
            log.warning(
                "adopt thin maps account=%s: %s",
                self.cfg.account_id or "default",
                e,
            )

    def _defer_after_order(self, fn: Callable[[], None]) -> None:
        self._after_order.append(fn)

    def _run_after_order(self) -> None:
        self._disk_hold_for_order = False
        if self._pool_mem_tick:
            self._pool_mem_tick = False
            self._pool_mem_only = max(0, int(self._pool_mem_only) - 1)
        jobs = self._after_order
        self._after_order = []
        for fn in jobs:
            try:
                fn()
            except Exception as e:
                log.warning("after order: %s", e)
        try:
            self._flush_trail_1s_pending()
        except Exception as e:
            log.warning("trail 1s flush: %s", e)
        try:
            self._kick_1m_tip_flush_after_order()
        except Exception as e:
            log.warning("1m tip flush kick: %s", e)
        try:
            self._kick_1h_tip_flush_after_order()
        except Exception as e:
            log.warning("1H tip flush kick: %s", e)

    def _save_freeze_from_memory(
        self,
        hour_key: str,
        *,
        kind: str,
        rets: dict[str, float],
        vols: dict[str, float],
    ) -> None:
        """Write the in-memory freeze after the order. Does not read candles."""

        def _job() -> None:
            fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
            use_rets = dict(rets or {})
            use_vols = dict(vols or {})
            px: dict[str, float] = {}
            if self._rank_freeze_key == str(hour_key) and fr:
                use_rets = dict(fr.get("rets") or use_rets)
                use_vols = dict(fr.get("vols") or use_vols)
                for a, b in dict(fr.get("px") or {}).items():
                    try:
                        fv = float(b)
                    except Exception:
                        continue
                    if fv > 0:
                        px[str(a)] = fv
            if not px:
                px = _memory_rank_px(hour_key)
            try:
                _save_entry_freeze_disk(
                    hour_key,
                    kind=kind,
                    rets=use_rets,
                    vols=use_vols,
                    px=px,
                )
            except Exception as e:
                log.warning("freeze disk after order: %s", e)

        threading.Thread(target=_job, name="board-freeze-disk", daemon=True).start()

    def _queue_rank_disk(self, hour_key: str, built: dict[str, Any], hour_ts: int) -> None:
        """Persist the rank after the order when this hour still has a wave to send."""
        if self._bj01_wave_pending():
            snap = dict(built)

            def _later(hk: str = hour_key, b: dict[str, Any] = snap) -> None:
                threading.Thread(
                    target=lambda: _save_1h_rank_disk(hk, b),
                    name="board-rank-disk",
                    daemon=True,
                ).start()

            self._defer_after_order(_later)
            if built.get("live_cur_no_wait_new"):
                self._defer_after_order(
                    lambda ts=int(hour_ts): self._kick_persist_new_hour_1h(ts)
                )
            return
        _save_1h_rank_disk(hour_key, built)
        if built.get("live_cur_no_wait_new"):
            try:
                self._kick_persist_new_hour_1h(int(hour_ts))
            except Exception:
                pass

    def _commit(self, out: dict[str, Any]) -> None:
        # Accounts that do not send still have to reach this gate, or the
        # ones that do send wait out the barrier. Exits run after the send.
        self.release_shared_fire()
        self._run_after_order()
        self._save_state()
        latest = self._latest_path()
        latest.parent.mkdir(parents=True, exist_ok=True)
        payload_obj = dict(out)
        # Chart reads this for 鍐绘 display (ticker freeze or 1H freeze).
        if (
            self._rank_freeze_key
            and isinstance(self._rank_freeze, dict)
            and self._rank_freeze.get("rets")
        ):
            payload_obj["board_freeze"] = {
                "hour_key": self._rank_freeze_key,
                "kind": str(self._rank_freeze.get("kind") or ""),
                "n_rets": len(self._rank_freeze.get("rets") or {}),
                "rets": dict(self._rank_freeze.get("rets") or {}),
                "vols": dict(self._rank_freeze.get("vols") or {}),
                "px": dict(self._rank_freeze.get("px") or {}),
            }
        # No provisional ticker board in payload — chart waits until 1H freeze exists.
        payload = json.dumps(payload_obj, ensure_ascii=False, indent=2)
        tmp = latest.with_suffix(latest.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, latest)
        # Persist per-hour snap for live-vs-BT prev-hour compare (cheap, local).
        try:
            bf = payload_obj.get("board_freeze") or {}
            hk = str(bf.get("hour_key") or self._rank_freeze_key or "")
            if hk and bf.get("rets"):
                snap_dir = account_runs_dir(self.cfg.account_id) / "hour_snaps"
                snap_dir.mkdir(parents=True, exist_ok=True)
                safe = hk.replace(":", "").replace("/", "-")
                snap_path = snap_dir / f"{safe}.json"
                legs = [
                    {
                        "inst_id": x.get("inst_id"),
                        "entry": x.get("entry"),
                        "sz": x.get("sz"),
                        "session_key": x.get("session_key"),
                        "side": x.get("side"),
                        "opened_ts": x.get("opened_ts"),
                    }
                    for x in (self.state.open_legs or [])
                    if isinstance(x, dict)
                ]
                snap_obj = {
                    "hour_key": hk,
                    "ts_bj": payload_obj.get("ts_bj"),
                    "equity": payload_obj.get("equity"),
                    "action": payload_obj.get("action"),
                    "reason": payload_obj.get("reason"),
                    "board_freeze": {
                        "hour_key": hk,
                        "kind": bf.get("kind"),
                        "n_rets": bf.get("n_rets"),
                        "rets": dict(bf.get("rets") or {}),
                        "vols": dict(bf.get("vols") or {}),
                        "px": dict(bf.get("px") or {}),
                    },
                    "open_legs": legs,
                    "session": payload_obj.get("session"),
                }
                # Freeze is hour-sticky: never overwrite an existing same-hour freeze
                # (restart mid-hour must keep the first stamp for BT parity).
                if snap_path.exists():
                    try:
                        old = json.loads(snap_path.read_text(encoding="utf-8"))
                        old_bf = old.get("board_freeze") if isinstance(old, dict) else None
                        if (
                            isinstance(old_bf, dict)
                            and str(old_bf.get("hour_key") or "") == hk
                            and _entry_freeze_usable(
                                old_bf, kind=str(bf.get("kind") or "")
                            )
                        ):
                            snap_obj["board_freeze"] = {
                                "hour_key": hk,
                                "kind": old_bf.get("kind"),
                                "n_rets": old_bf.get("n_rets")
                                or len(old_bf.get("rets") or {}),
                                "rets": dict(old_bf.get("rets") or {}),
                                "vols": dict(old_bf.get("vols") or {}),
                                "px": {
                                    str(k): float(v)
                                    for k, v in dict(old_bf.get("px") or {}).items()
                                    if float(v or 0) > 0
                                }
                                or dict(bf.get("px") or {}),
                            }
                    except Exception:
                        pass
                snap_tmp = snap_path.with_suffix(snap_path.suffix + ".tmp")
                snap_tmp.write_text(
                    json.dumps(snap_obj, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                os.replace(snap_tmp, snap_path)
        except Exception as e:
            log.debug("hour snap save skip: %s", e)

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
        # Network blip 鈫?do not treat as empty account (avoids false wait_funds).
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
            mode = str(row.get("posMode") or "").strip()
            if not mode:
                # Empty payload is not proof of net_mode 鈥?keep last known.
                log.warning("account config: empty posMode 鈥?keep last=%s", self._pos_mode)
                return bool(self._pos_mode_ok)
            self._pos_mode = mode
            self._pos_mode_ok = True
            return True
        except Exception as e:
            log.warning("account config: %s", e)
            # Keep last good mode; refuse trading paths if never succeeded
            return bool(self._pos_mode_ok)

    def _untracked_side_exposure(self, side: str = "short") -> list[tuple[str, float]]:
        """Exchange size on side not covered by local open_legs (missing-state risk)."""
        if self.cfg.dry_run:
            return []
        want = "long" if str(side).lower() == "long" else "short"
        local: dict[str, float] = {}
        for leg in self.state.open_legs:
            if self._leg_side(leg) != want:
                continue
            inst = str(leg.get("inst_id") or "")
            if inst:
                local[inst] = local.get(inst, 0.0) + float(leg.get("sz") or 0)
        out: list[tuple[str, float]] = []
        for inst, sides in self._swap_exposures().items():
            exch = float(sides.get(want) or 0)
            expected = float(local.get(inst) or 0)
            excess = exch - expected
            if excess > 1e-6:
                out.append((inst, excess))
        return out

    def _untracked_short_exposure(self) -> list[tuple[str, float]]:
        return self._untracked_side_exposure("short")

    def _untracked_any_exposure(self) -> list[tuple[str, str, float]]:
        """(inst, side, excess) for any untracked long/short."""
        out: list[tuple[str, str, float]] = []
        for side in ("short", "long"):
            for inst, excess in self._untracked_side_exposure(side):
                out.append((inst, side, excess))
        return out

    def preflight(self) -> list[dict[str, Any]]:
        """Account checks before live. Uses short OKX timeouts so GUI never looks hung."""
        checks: list[dict[str, Any]] = []
        # Default live client is timeout=30 retries=6 (~minutes on bad path).
        # Preflight must fail fast and surface errors.
        old_to = float(getattr(self.client, "timeout", 30.0) or 30.0)
        old_req = self.client.request

        def _fast_request(*args: Any, **kwargs: Any) -> dict[str, Any]:
            kwargs.setdefault("retries", 2)
            return old_req(*args, **kwargs)

        self.client.timeout = min(old_to, 12.0)
        self.client.request = _fast_request  # type: ignore[method-assign]
        try:
            self._refresh_account_mode()
            if self.cfg.require_hedge and not self._pos_mode_ok:
                for _try in range(4):
                    time.sleep(0.8 + 0.4 * _try)
                    if self._refresh_account_mode():
                        break
            eq = self._equity()
            ok_eq = eq >= 50.0
            checks.append(
                {
                    "name": "equity",
                    "ok": ok_eq,
                    "detail": eq,
                    "hint": "recovered",
                }
            )
            if self.cfg.require_hedge and not self._pos_mode_ok:
                hedge_ok = False
                pos_detail = "unknown(account_config_fetch_failed)"
            else:
                hedge_ok = (not self.cfg.require_hedge) or self._pos_mode == "long_short_mode"
                pos_detail = self._pos_mode
            checks.append(
                {
                    "name": "pos_mode",
                    "ok": hedge_ok,
                    "detail": pos_detail,
                    "hint": "闇€鍙屽悜鎸佷粨 long_short_mode",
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
                checks.append(
                    {"name": "set_lever_probe", "ok": True, "detail": self.cfg.lever}
                )
            except Exception as e:
                checks.append(
                    {"name": "set_lever_probe", "ok": False, "detail": str(e)[:160]}
                )
        finally:
            try:
                self.client.timeout = old_to
            except Exception:
                pass
            try:
                self.client.request = old_req  # type: ignore[method-assign]
            except Exception:
                pass
        path = account_runs_dir(self.cfg.account_id) / "live_board_crush_preflight.json"
        path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
        latest = account_runs_dir(self.cfg.account_id) / "live_preflight_latest.json"
        latest.write_text(
            json.dumps(
                {"strategy": "board_crush_F_flip05", "checks": checks},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        for c in checks:
            log.info("preflight %s ok=%s detail=%s", c["name"], c["ok"], c.get("detail"))
        return checks

    def preflight_failed(self, checks: Optional[list[dict[str, Any]]] = None) -> Optional[str]:
        """Return human-readable blocker, or None if live may proceed."""
        rows = checks if checks is not None else self.preflight()
        for name, msg in (
            ("equity", "鏉冪泭杩囦綆(<50U)"),
            ("pos_mode", "闇€ OKX 鍙屽悜鎸佷粨 long_short_mode"),
        ):
            row = next((c for c in rows if c.get("name") == name), None)
            if row and not row.get("ok"):
                detail = row.get("detail")
                return f"{msg}: {detail}"
        lev = next((c for c in rows if c.get("name") == "set_lever_probe"), None)
        if lev and not lev.get("ok"):
            return f"璁炬潬鏉嗗け璐? {lev.get('detail')}"
        if self._state_file_missing and not self.cfg.dry_run:
            old_to = float(getattr(self.client, "timeout", 30.0) or 30.0)
            old_req = self.client.request

            def _fast_request(*args: Any, **kwargs: Any) -> dict[str, Any]:
                kwargs.setdefault("retries", 2)
                return old_req(*args, **kwargs)

            self.client.timeout = min(old_to, 12.0)
            self.client.request = _fast_request  # type: ignore[method-assign]
            try:
                bad = self._untracked_any_exposure()
            finally:
                try:
                    self.client.timeout = old_to
                except Exception:
                    pass
                try:
                    self.client.request = old_req  # type: ignore[method-assign]
                except Exception:
                    pass
            if bad:
                detail = ", ".join(f"{i}/{s}:{x:.4f}" for i, s, x in bad[:5])
                return (
                    f"鐘舵€佹枃浠剁己澶?{self._state_path()})浣嗕氦鏄撴墍鏈夋湭璺熻釜浠撲綅({detail})锛?"
                    "璇锋仮澶嶇姸鎬佹枃浠跺悗鍐嶅惎鍔紝鍕挎竻绌轰互鍏嶈骞充粨浣?"
                )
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
        """Instrument pool for legacy (non board_rank_1h) snaps only.

        Anytime F with board_rank_1h scans full USDT-SWAP then Top250 by 1H
        quote-vol (BT board_open_nh). This helper is ticker-liquid — do not use
        it for entry ranking when board_rank_1h is on.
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
                last = float(t.get("last") or 0)
                vol = _ticker_quote_vol_usdt(t)
            except Exception:
                continue
            if last <= 0 or vol < self.cfg.min_vol:
                continue
            rows.append((vol, inst))
        rows.sort(reverse=True)
        return [i for _, i in rows[: max(int(n), 12)]]

    def _swap_universe_all(self) -> list[str]:
        """All USDT-SWAP (no ticker-vol prefilter) 鈥?BT scans full universe then vol-gates."""
        tickers = self._public_get(
            "/api/v5/market/tickers",
            {"instType": "SWAP"},
            retries=2,
            timeout=8.0,
        ).get("data") or []
        out: list[str] = []
        for t in tickers:
            inst = str(t.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            base = inst.split("-")[0]
            if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")):
                continue
            out.append(inst)
        return out

    def _load_1h_rows_tip(
        self, inst: str, *, need_ts: int | None = None, allow_tip: bool = True
    ) -> list[list[str]]:
        """Disk 1H + optional tip for open-Nh + trailing vol.

        If ``need_ts`` is already on disk, skip network tip (big win for chart /
        repeated hour builds). When recent closed bars are complete, tip only a
        few bars (new hour open) instead of 36.
        """
        if not allow_tip:
            cached = self._thin_1h_cached(str(inst), need_ts)
            if cached is not None:
                return cached
            if int(getattr(self, "_pool_mem_only", 0) or 0) > 0:
                self._pool_mem_miss = int(getattr(self, "_pool_mem_miss", 0) or 0) + 1
                return []
        stored: list[list[str]] = []
        try:
            stored = load_stored_candles(inst, "1H") or []
        except Exception:
            stored = []
        have_need = False
        if need_ts is not None and stored:
            try:
                want = int(need_ts)
                for r in stored:
                    if int(float(r[0])) == want:
                        have_need = True
                        break
            except Exception:
                have_need = False
        if allow_tip and not have_need:
            tip_limit = 36
            # Warm disk 鈫?only need the new hour open (+ a few forming bars).
            try:
                floor = int(need_ts) if need_ts is not None else bj_hour_floor_ms()
                present, need, _ = recent_1h_closed_coverage(
                    stored, need_bars=24, hour_floor_ms=floor
                )
                if present >= need:
                    tip_limit = 5
            except Exception:
                tip_limit = 36
            # Optional override: BOARD_1H_TIP_LIMIT=8
            raw_tip = (os.getenv("BOARD_1H_TIP_LIMIT") or "").strip()
            if raw_tip:
                try:
                    tip_limit = max(3, min(100, int(float(raw_tip))))
                except Exception:
                    pass
            tip: list[list[str]] = []
            try:
                tip = fetch_tip_candles(inst, "1H", limit=tip_limit) or []
            except Exception:
                tip = []
            if tip and stored:
                return _1h_rows_keep_recent(
                    merge_by_ts(stored, tip), need_ts=need_ts
                )
            return _1h_rows_keep_recent(tip or stored, need_ts=need_ts)
        return _1h_rows_keep_recent(stored, need_ts=need_ts)

    def ensure_1h_history_for_board(
        self,
        *,
        need_bars: int = 24,
        on_progress: Optional[Callable[[int, int, float], None]] = None,
    ) -> dict[str, Any]:
        """Startup: fill missing last ``need_bars`` closed 1H bars for full universe.

        Skip with BOARD_1H_ENSURE=0. Speeds hour-open freeze (disk complete 鈫?light tip).
        """
        raw = (os.getenv("BOARD_1H_ENSURE") or os.getenv("OKXUAI_BOARD_1H_ENSURE") or "1").strip().lower()
        if raw in {"0", "false", "no", "off"}:
            log.info("BOARD 1H history ensure skipped (BOARD_1H_ENSURE=0)")
            return {"skipped": True, "n": 0, "ok_n": 0, "sec": 0.0}
        from .runtime_limits import rank_max_workers

        insts = self._swap_universe_all()
        log.info(
            "BOARD 1H history ensure start n=%d need_bars=%d workers=%d",
            len(insts),
            need_bars,
            rank_max_workers(),
        )
        out = ensure_universe_recent_1h(
            insts,
            need_bars=int(need_bars),
            max_workers=rank_max_workers(),
            on_progress=on_progress,
        )
        log.info(
            "BOARD 1H history ensure done n=%s ok=%s filled=%s fail=%s sec=%s",
            out.get("n"),
            out.get("ok_n"),
            out.get("filled_n"),
            out.get("fail_n"),
            out.get("sec"),
        )
        return out

    def _boundary_open_px(self, hour_ts: int) -> tuple[dict[str, float], str]:
        """On-time open(H): ``t59`` (HH:59:59), ``h00`` (the hour itself), or ``miss``."""
        with self._hour_end_px_lock:
            hit = self._hour_end_px.get(int(hour_ts)) or {}
        if not isinstance(hit, dict):
            return {}, ""
        px = hit.get("px") if isinstance(hit.get("px"), dict) else hit
        src = str(hit.get("src") or "")
        out: dict[str, float] = {}
        for k, v in dict(px or {}).items():
            try:
                fv = float(v)
            except Exception:
                continue
            if fv > 0:
                out[str(k)] = fv
        return out, src

    def _wait_fire(self, when: datetime) -> bool:
        """Sleep until `when`. Chunk waits; spin the last 15ms.

        Windows ``Event.wait`` on a multi-second timeout can return 1–2s late
        under load (h00 late_ms≈2100). Cap each wait at 50ms and re-check the
        clock so we cannot overshoot past the fire time by seconds.
        """
        while not self._hour_end_stop.is_set():
            delay = (when - datetime.now(BJ)).total_seconds()
            if delay <= 0:
                return True
            if delay > 0.02:
                self._hour_end_stop.wait(min(0.05, max(0.0, delay - 0.015)))
                continue
            while datetime.now(BJ) < when:
                if self._hour_end_stop.is_set():
                    return False
            return True
        return False

    def _snap_boundary_last(
        self,
        hour_ts: int,
        src: str,
        sess: requests.Session | None = None,
    ) -> bool:
        """One ticker pull. First response that comes back for this hour wins.

        t59 and h00 run together. A response is kept even if it lands a few
        milliseconds after the hour. The slower pull does not replace it.
        """
        hour_ts = int(hour_ts)
        with self._hour_end_px_lock:
            prev = self._hour_end_px.get(hour_ts) or {}
            if str(prev.get("src") or "") in {"t59", "h00"}:
                already = True
            else:
                already = False
        if already:
            self._blag_build_from_boundary(hour_ts)
            threading.Thread(
                target=self._thin_build_from_boundary,
                args=(hour_ts,),
                name="board-thin-boundary",
                daemon=True,
            ).start()
            return True
        own_sess = sess is None
        if sess is None:
            sess = requests.Session()
            sess.trust_env = False
        t0 = time.perf_counter()
        try:
            r = sess.get(
                f"{PUBLIC}/api/v5/market/tickers",
                params={"instType": "SWAP"},
                timeout=3.0,
            )
            r.raise_for_status()
            payload = r.json()
        except Exception as e:
            log.warning("BOARD %s snap failed hour_ts=%s: %s", src, hour_ts, e)
            return False
        finally:
            if own_sess:
                try:
                    sess.close()
                except Exception:
                    pass
        done_ms = int(datetime.now(BJ).timestamp() * 1000)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        if str(payload.get("code")) != "0":
            log.warning("BOARD %s bad code hour_ts=%s %s", src, hour_ts, payload.get("code"))
            return False
        kept: dict[str, float] = {}
        ts_lo = ts_hi = 0
        for t in payload.get("data") or []:
            inst = str(t.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            try:
                last = float(t.get("last") or 0)
                ts = int(float(t.get("ts") or 0))
            except Exception:
                continue
            if last <= 0:
                continue
            kept[inst] = last
            if ts_lo <= 0 or ts < ts_lo:
                ts_lo = ts
            if ts > ts_hi:
                ts_hi = ts
        if not kept:
            log.warning("BOARD %s empty hour_ts=%s", src, hour_ts)
            return False
        lost = False
        with self._hour_end_px_lock:
            prev = self._hour_end_px.get(hour_ts) or {}
            prev_src = str(prev.get("src") or "")
            if prev_src in {"t59", "h00"}:
                log.info(
                    "BOARD %s lost race hour_ts=%s already=%s recv_ms=%s elapsed_ms=%s",
                    src,
                    hour_ts,
                    prev_src,
                    done_ms,
                    elapsed_ms,
                )
                lost = True
            else:
                self._hour_end_px = {hour_ts: {"src": src, "px": kept}}
        if lost:
            self._blag_build_from_boundary(hour_ts)
            threading.Thread(
                target=self._thin_build_from_boundary,
                args=(hour_ts,),
                name="board-thin-boundary",
                daemon=True,
            ).start()
            return False
        # Seed sticky cache so :00 fire can reuse without a second full SWAP pull.
        try:
            self._remember_px(kept)
        except Exception:
            pass
        log.info(
            "BOARD %s win hour_ts=%s n=%s ticker_ts=%s..%s recv_ms=%s elapsed_ms=%s",
            src,
            hour_ts,
            len(kept),
            ts_lo,
            ts_hi,
            done_ms,
            elapsed_ms,
        )
        self._blag_build_from_boundary(hour_ts)
        # Thin+div_entry must not block t59/h00 (was ~17s with gap-fill HTTP).
        threading.Thread(
            target=self._thin_build_from_boundary,
            args=(hour_ts,),
            name="board-thin-boundary",
            daemon=True,
        ).start()
        return True

    def _mark_boundary_miss(self, hour_ts: int) -> None:
        hour_ts = int(hour_ts)
        with self._hour_end_px_lock:
            prev = self._hour_end_px.get(hour_ts) or {}
            if str(prev.get("src") or "") in {"t59", "h00"}:
                return
            self._hour_end_px = {hour_ts: {"src": "miss", "px": {}}}
        log.warning("BOARD boundary missed both t59 and h00 hour_ts=%s", hour_ts)

    def start_hour_end_px(
        self, *, stop_flag: Optional[Callable[[], bool]] = None
    ) -> None:
        """Each hour: pull 59s and the hour together. First response is open(H)."""
        if not bool(getattr(self.cfg, "board_rank_1h", False)):
            return
        if self._hour_end_thread is not None and self._hour_end_thread.is_alive():
            return
        self._hour_end_stop.clear()

        def _loop() -> None:
            log.info(
                "BOARD boundary px loop start sim_hour=%s",
                (os.getenv("D_SIM_ORDER_HOUR") or "-").strip() or "-",
            )
            while not self._hour_end_stop.is_set():
                if stop_flag and stop_flag():
                    break
                now = datetime.now(BJ)
                nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                entry_hour = self._bj01_entry_hour(nxt.hour)

                def _sleep_until(when: datetime) -> bool:
                    """True if stop set before ``when``. Chunked (Windows-safe)."""
                    while not self._hour_end_stop.is_set():
                        delay = (when - datetime.now(BJ)).total_seconds()
                        if delay <= 0:
                            return False
                        if self._hour_end_stop.wait(min(0.05, delay)):
                            return True
                    return True

                if entry_hour and self._thin_pre_on():
                    # Tip prime + thin 1h: lead from hist warm max (see helper).
                    pre_sec = float(board_thin_preload_sec())
                    if _sleep_until(nxt - timedelta(seconds=pre_sec)):
                        break
                    threading.Thread(
                        target=self._thin_preload_1h,
                        args=(nxt,),
                        name="board-thin-prep",
                        daemon=True,
                    ).start()
                if entry_hour and self._blag_on():
                    mins = self._blag_mins()
                    wake_blag = (
                        nxt - timedelta(minutes=mins) + timedelta(seconds=5)
                    )
                    if _sleep_until(wake_blag):
                        break
                    threading.Thread(
                        target=self._blag_prefetch_lookback,
                        args=(nxt,),
                        name="board-blag-prep",
                        daemon=True,
                    ).start()
                # Flat-short decision uses the last 1m already closed. Finish
                # it before the hour so the order tick does not pull majors.
                if entry_hour:
                    # 50s: majors read + flatten, then the 30s re-entry wait
                    # ends before the hour so the open is not held.
                    if _sleep_until(nxt - timedelta(seconds=50)):
                        break
                    try:
                        self.prepare_major_flat_before_hour(nxt)
                    except Exception as e:
                        log.warning("major flat prepare: %s", e)
                # Account prep at T-20s (was T-3 / briefly T-50). Must stay
                # within take_entry_prep freshness (30s) so :00 can reuse eq.
                if entry_hour and _sleep_until(nxt - timedelta(seconds=20)):
                    break
                if entry_hour:
                    threading.Thread(
                        target=self.prep_entry_peers,
                        args=(nxt,),
                        name="board-entry-prep",
                        daemon=True,
                    ).start()
                # Arm both pulls at T-2s. Each thread opens the HTTP session
                # first, then spins to its send time, so the request is not
                # 500ms late the way Event.wait was at 16:00.
                if _sleep_until(nxt - timedelta(seconds=2)):
                    break
                if stop_flag and stop_flag():
                    break
                hour_ms = int(nxt.timestamp() * 1000)
                finished: dict[str, bool] = {"t59": False, "h00": False}
                fin_lock = threading.Lock()

                def _run(src: str, fire_at: datetime) -> None:
                    sess = requests.Session()
                    sess.trust_env = False
                    try:
                        if not self._wait_fire(fire_at):
                            return
                        late_ms = int(
                            (datetime.now(BJ) - fire_at).total_seconds() * 1000
                        )
                        log.info(
                            "BOARD %s send hour_ts=%s late_ms=%s",
                            src,
                            hour_ms,
                            late_ms,
                        )
                        self._snap_boundary_last(hour_ms, src, sess=sess)
                    except Exception as e:
                        log.warning("BOARD %s capture: %s", src, e)
                    finally:
                        try:
                            sess.close()
                        except Exception:
                            pass
                        with fin_lock:
                            finished[src] = True

                threading.Thread(
                    target=_run,
                    args=("t59", nxt - timedelta(seconds=1)),
                    name="board-t59-req",
                    daemon=True,
                ).start()
                threading.Thread(
                    target=_run,
                    args=("h00", nxt),
                    name="board-h00-req",
                    daemon=True,
                ).start()
                deadline = float(nxt.timestamp()) + 6.0
                while time.time() < deadline and not self._hour_end_stop.is_set():
                    with fin_lock:
                        if finished["t59"] and finished["h00"]:
                            break
                    if self._hour_end_stop.wait(0.05):
                        break
                _px, _src = self._boundary_open_px(hour_ms)
                if _src not in {"t59", "h00"}:
                    self._mark_boundary_miss(hour_ms)
                # Non-entry hours: one wash at the hour, same clock as the
                # backtest. Entry hours already flattened ~50s earlier.
                if not entry_hour:
                    try:
                        self._maybe_flat_shorts_major_up(nxt.strftime("%Y-%m-%d"))
                    except Exception as e:
                        log.warning("major flat hour: %s", e)
                if self._hour_end_stop.wait(3.0):
                    break
            log.info("BOARD boundary px loop stop")

        self._hour_end_thread = threading.Thread(
            target=_loop, name="board-t59-px", daemon=True
        )
        self._hour_end_thread.start()

    def start_1h_board_prewarm(
        self,
        *,
        interval_sec: float | None = None,
        stop_flag: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Daemon: periodically tip/gap-fill full-universe 1H so freeze stays fast."""
        if not bool(getattr(self.cfg, "board_rank_1h", False)):
            return
        try:
            self.start_hour_end_px(stop_flag=stop_flag)
        except Exception as e:
            log.warning("BOARD t59 start: %s", e)
        raw = (os.getenv("BOARD_1H_PREWARM") or os.getenv("OKXUAI_BOARD_1H_PREWARM") or "1").strip().lower()
        if raw in {"0", "false", "no", "off"}:
            log.info("BOARD 1H prewarm disabled")
            return
        if self._1h_prewarm_thread is not None and self._1h_prewarm_thread.is_alive():
            return
        if interval_sec is None:
            try:
                interval_sec = float(
                    (os.getenv("BOARD_1H_PREWARM_SEC") or os.getenv("OKXUAI_BOARD_1H_PREWARM_SEC") or "480").strip()
                    or 480
                )
            except Exception:
                interval_sec = 480.0
        interval_sec = max(120.0, float(interval_sec))
        self._1h_prewarm_stop.clear()

        def _loop() -> None:
            from .runtime_limits import prewarm_max_workers
            from .history import (
                bj_hour_floor_ms,
                load_stored_candles,
                recent_1h_closed_coverage,
            )
            from concurrent.futures import ThreadPoolExecutor, as_completed

            workers = prewarm_max_workers()
            log.info(
                "BOARD 1H prewarm loop start interval=%.0fs workers=%d",
                interval_sec,
                workers,
            )
            while not self._1h_prewarm_stop.is_set():
                if stop_flag and stop_flag():
                    break
                if self._entry_disk_quiet():
                    if not getattr(self, "_prewarm_paused_logged", False):
                        self._prewarm_paused_logged = True
                        log.info("BOARD 1H prewarm paused until after entry")
                    if self._1h_prewarm_stop.wait(1.0):
                        break
                    continue
                self._prewarm_paused_logged = False
                t0 = time.time()
                tip_n = 0
                skip_n = 0
                try:
                    insts = self._swap_universe_all()
                    floor_ms = bj_hour_floor_ms()

                    def _one(inst: str) -> str:
                        """Return 'tip' | 'skip' | 'err'."""
                        if self._entry_disk_quiet():
                            return "skip"
                        try:
                            stored = load_stored_candles(inst, "1H") or []
                            have_hour = False
                            if stored:
                                try:
                                    have_hour = any(
                                        int(float(r[0])) == int(floor_ms)
                                        for r in stored[-4:]
                                    )
                                except Exception:
                                    have_hour = False
                            present, need, _ = recent_1h_closed_coverage(
                                stored, need_bars=24, hour_floor_ms=int(floor_ms)
                            )
                            # Disk already warm for this hour 鈫?no HTTP (CPU/IO saver).
                            if have_hour and present >= need:
                                return "skip"
                            ensure_candles(
                                inst,
                                "1H",
                                limit=48,
                                min_bars=26,
                                tip_limit=5,
                                refresh_tip=True,
                                seed_months=0.12,
                            )
                            return "tip"
                        except Exception:
                            return "err"

                    with ThreadPoolExecutor(max_workers=workers) as ex:
                        futs = [ex.submit(_one, i) for i in insts]
                        done = 0
                        for fut in as_completed(futs):
                            if self._1h_prewarm_stop.is_set() or (
                                stop_flag and stop_flag()
                            ):
                                break
                            try:
                                st = fut.result()
                            except Exception:
                                st = "err"
                            if st == "tip":
                                tip_n += 1
                            elif st == "skip":
                                skip_n += 1
                            done += 1
                            # Yield CPU so live ticks / OS stay responsive on 1-core.
                            if workers <= 2 and done % 20 == 0:
                                time.sleep(0.05)
                    # Do NOT kick full-universe 1H rank rebuild here 鈥?that pegs CPU.
                    # Hour-open freeze builds on demand; disk tip above is enough prep.
                    log.info(
                        "BOARD 1H prewarm pass n=%d tip=%d skip=%d sec=%.1f workers=%d",
                        len(insts),
                        tip_n,
                        skip_n,
                        time.time() - t0,
                        workers,
                    )
                except Exception as e:
                    log.warning("BOARD 1H prewarm pass failed: %s", e)
                # Wait interval (wake early on stop).
                left = interval_sec
                while left > 0 and not self._1h_prewarm_stop.is_set():
                    if stop_flag and stop_flag():
                        break
                    step = min(5.0, left)
                    try:
                        self.ensure_next_hour_board_stage()
                    except Exception:
                        pass
                    self._1h_prewarm_stop.wait(timeout=step)
                    left -= step
            log.info("BOARD 1H prewarm loop stop")

        self._1h_prewarm_thread = threading.Thread(
            target=_loop, name="board-1h-prewarm", daemon=True
        )
        self._1h_prewarm_thread.start()

    def stop_1h_board_prewarm(self) -> None:
        self._1h_prewarm_stop.set()
        self._hour_end_stop.set()

    def _kick_persist_new_hour_1h(self, hour_ts: int) -> None:
        """After local freeze: HTTP-merge new 1H rows to disk without blocking entries."""
        hour_ts = int(hour_ts)
        kicked = getattr(self, "_1h_new_persist_hours", None)
        if kicked is None:
            self._1h_new_persist_hours = set()
            kicked = self._1h_new_persist_hours
        if hour_ts in kicked:
            return
        kicked.add(hour_ts)

        def _job() -> None:
            try:
                from concurrent.futures import ThreadPoolExecutor, as_completed

                from .runtime_limits import rank_max_workers

                insts = self._swap_universe_all()
                n_ok = 0
                t0 = time.time()
                workers = max(2, min(8, rank_max_workers()))

                def _one(inst: str) -> bool:
                    try:
                        ensure_candles(
                            inst,
                            "1H",
                            limit=48,
                            min_bars=8,
                            tip_limit=5,
                            refresh_tip=True,
                            seed_months=0.12,
                        )
                        return True
                    except Exception:
                        return False

                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = [ex.submit(_one, i) for i in insts]
                    for fut in as_completed(futs):
                        try:
                            if fut.result():
                                n_ok += 1
                        except Exception:
                            continue
                log.info(
                    "BOARD 1H persist-new-hour done n=%d ok=%d sec=%.1f hour_ts=%s",
                    len(insts),
                    n_ok,
                    time.time() - t0,
                    hour_ts,
                )
            except Exception as e:
                log.warning("BOARD 1H persist-new-hour failed: %s", e)

        threading.Thread(
            target=_job, name="board-1h-persist-new", daemon=True
        ).start()

    def _hour_stage_key(self, hour_ts: int, rank_h: int | None = None) -> str:
        rh = max(
            1,
            int(
                rank_h
                if rank_h is not None
                else (getattr(self.cfg, "board_rank_h", 24) or 24)
            ),
        )
        return f"{int(hour_ts)}_r{rh}"

    def _hour_stage_target_ts(self) -> int | None:
        """Hour open we should pre-scan for: next hour in last N sec, else current in first 20s."""
        try:
            floor = int(bj_hour_floor_ms())
        except Exception:
            return None
        now_ms = int(datetime.now(BJ).timestamp() * 1000)
        into = now_ms - floor
        left = HOUR_MS - into
        stage_ms = int(board_stage_pre_sec() * 1000)
        if 0 <= into < 20_000:
            return floor
        if 0 < left <= stage_ms:
            return floor + HOUR_MS
        return None

    def _peek_hour_stage(
        self, hour_ts: int, rank_h: int | None = None
    ) -> dict[str, Any] | None:
        """Return a *complete* hour stage. Density is checked at rank/usable time.

        Do not hide a finished stage when ``o_nh`` is 20–29 — that made thin prep
        log "no stage" and skip freeze entirely, so quiet hours never recovered.
        """
        key = self._hour_stage_key(hour_ts, rank_h)
        with _HOUR_STAGE_LOCK:
            hit = _HOUR_STAGE.get(key)
        if not isinstance(hit, dict):
            return None
        if int(hit.get("hour_ts") or 0) != int(hour_ts):
            return None
        if not _hour_stage_complete(hit):
            return None
        return hit

    def _rank_from_hour_stage(
        self,
        staged: dict[str, Any],
        ticker_last: dict[str, float],
        *,
        hour_ts: int,
        liquid_n: int,
        min_vol: float,
    ) -> dict[str, Any]:
        o_nh = dict(staged.get("o_nh") or {})
        vols_in = dict(staged.get("vol") or {})
        form_c = dict(staged.get("form_close") or {})
        # Live→BT: prefer stage vols already refreshed in background (fill_gaps).
        # Hot path: disk-only recompute — never HTTP ensure here (blocks :00).
        if bool(staged.get("vols_bt_parity")) and vols_in:
            vols_bt = {str(k): float(v) for k, v in vols_in.items()}
        else:
            vols_bt = _trailing_quote_vol_24h_disk(
                int(hour_ts), list(o_nh.keys()), fill_gaps=False
            )
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        opens: dict[str, float] = {}
        n_src = {"1h_open": 0, "t59": 0, "h00": 0, "ticker_last": 0, "prev_close": 0}
        pre_px, bsrc = self._boundary_open_px(int(hour_ts))
        have_boundary = bsrc in {"t59", "h00", "miss"}
        n_vol_fix = 0
        for inst, o_prev in o_nh.items():
            try:
                o_prev_f = float(o_prev)
            except Exception:
                continue
            if o_prev_f <= 0:
                continue
            vol_stage = float(vols_in.get(inst) or 0)
            vol = float(vols_bt.get(inst) or vol_stage or 0)
            if vol_stage > 0 and abs(vol - vol_stage) > max(1.0, vol_stage * 1e-4):
                n_vol_fix += 1
            if vol < min_vol:
                continue
            tl = 0.0
            try:
                tl = float(ticker_last.get(inst) or 0)
            except Exception:
                tl = 0.0
            pre = 0.0
            try:
                pre = float(pre_px.get(inst) or 0)
            except Exception:
                pre = 0.0
            if pre > 0 and bsrc in {"t59", "h00"}:
                o_now, src = pre, bsrc
            elif have_boundary:
                o_now, src = 0.0, ""
            elif tl > 0:
                o_now, src = tl, "ticker_last"
            else:
                try:
                    o_now = float(form_c.get(inst) or 0)
                except Exception:
                    o_now = 0.0
                src = "prev_close" if o_now > 0 else ""
            if o_now <= 0:
                continue
            if src in n_src:
                n_src[src] += 1
            rets[inst] = o_now / o_prev_f - 1.0
            vols[inst] = vol
            opens[inst] = o_now
        if n_vol_fix:
            log.info(
                "BOARD vols BT-parity stage hour_ts=%s fixed=%d/%d",
                int(hour_ts),
                n_vol_fix,
                len(o_nh),
            )
        if liquid_n > 0 and len(vols) > liquid_n:
            keep = set(sorted(vols, key=vols.get, reverse=True)[:liquid_n])
            rets = {k: rets[k] for k in keep}
            vols = {k: vols[k] for k in keep}
            opens = {k: opens[k] for k in keep if k in opens}
        return {
            "rets": rets,
            "vols": vols,
            "px": opens,
            "n_scan": int(staged.get("n_scan") or len(o_nh)),
            "n_ok": len(rets),
            "hour_ts": int(hour_ts),
            "open_src": n_src,
            "live_cur_no_wait_new": True,
            "from_stage": True,
            "vols_bt_parity": True,
            "fill_px": {
                str(k): float(v)
                for k, v in dict(ticker_last or {}).items()
                if float(v or 0) > 0
            },
        }

    def _stage_want_late_vol_refresh(
        self, hit: dict[str, Any], target: int
    ) -> bool:
        """Re-bake vols/membership once near :00 if the first pass was too early.

        Default T−260 finishes with margin before div/t59 (~151s stage) — no
        second scan. Only refresh when first bake led open by ≥2m.
        """
        if not _hour_stage_complete(hit):
            return False
        if bool(hit.get("late_vol_refresh")):
            return False
        # Forming bar was already pulled once in the first pass.
        if int(hit.get("n_tip") or 0) > 0 and bool(hit.get("vols_bt_parity")):
            return False
        try:
            now_ms = int(datetime.now(BJ).timestamp() * 1000)
        except Exception:
            return False
        left = int(target) - now_ms
        if left > 90_000 or left <= 5_000:
            return False
        try:
            staged_at = float(hit.get("staged_at") or 0.0)
        except Exception:
            staged_at = 0.0
        if staged_at <= 0:
            return True
        # How early the first complete was relative to hour open.
        lead_sec = (float(target) / 1000.0) - staged_at
        return lead_sec >= 120.0

    def ensure_next_hour_board_stage(self, *, rank_h: int | None = None) -> dict[str, Any] | None:
        """Pre-scan local 1H for the upcoming (or just-opened) hour. No ticker yet."""
        if not bool(getattr(self.cfg, "board_rank_1h", False)):
            return None
        if _board_wait_new_1h_bar():
            return None
        target = self._hour_stage_target_ts()
        if target is None:
            return None
        rh = max(
            1,
            int(
                rank_h
                if rank_h is not None
                else (getattr(self.cfg, "board_rank_h", 24) or 24)
            ),
        )
        key = self._hour_stage_key(target, rh)
        late = False
        with _HOUR_STAGE_LOCK:
            hit = _HOUR_STAGE.get(key)
            if _hour_stage_complete(hit):
                if (
                    key not in _HOUR_STAGE_BUILDING
                    and self._stage_want_late_vol_refresh(hit, int(target))
                ):
                    late = True
                    _HOUR_STAGE_BUILDING.add(key)
                else:
                    return hit
            elif key in _HOUR_STAGE_BUILDING:
                return hit if isinstance(hit, dict) else None
            else:
                _HOUR_STAGE_BUILDING.add(key)

        def _run() -> None:
            t0 = time.time()
            try:
                payload = self._build_hour_stage_disk(int(target), rank_h=rh)
                # Vol and the forming bar are already in this pass. Do not
                # re-read 1H files or pull the last bar again.
                if late and isinstance(payload, dict):
                    payload["late_vol_refresh"] = True
                self._store_hour_stage(key, payload)
                try:
                    self._thin_cover_stage(int(target), payload)
                except Exception as e:
                    log.warning("thin cover stage: %s", e)
                log.info(
                    "BOARD 1H stage hour_ts=%s complete=%s n_got=%s/%s n_o_nh=%s "
                    "n_vol=%s n_tip=%s late=%s sec=%.2f",
                    target,
                    bool((payload or {}).get("complete")),
                    int((payload or {}).get("n_got") or 0),
                    int((payload or {}).get("n_scan") or 0),
                    len((payload or {}).get("o_nh") or {}),
                    len((payload or {}).get("vol") or {}),
                    int((payload or {}).get("n_tip") or 0),
                    bool(late),
                    time.time() - t0,
                )
                # First div: finish before t59 names (lead = hist max filter).
                try:
                    if _hour_stage_complete(payload) and self._thin_pre_on():
                        self._kick_div_entry_prestage_delayed(
                            int(target), payload
                        )
                except Exception as e:
                    log.warning("div_entry prestage kick: %s", e)
            except Exception as e:
                log.warning("BOARD 1H stage failed hour_ts=%s: %s", target, e)
            finally:
                with _HOUR_STAGE_LOCK:
                    _HOUR_STAGE_BUILDING.discard(key)

        threading.Thread(
            target=_run,
            name=f"board-1h-stage-{'late-' if late else ''}{int(target)}",
            daemon=True,
        ).start()
        with _HOUR_STAGE_LOCK:
            return _HOUR_STAGE.get(key) if isinstance(_HOUR_STAGE.get(key), dict) else None

    def _store_hour_stage(self, key: str, payload: dict[str, Any] | None) -> None:
        if not _hour_stage_complete(payload):
            return
        with _HOUR_STAGE_LOCK:
            _HOUR_STAGE[key] = payload
            for k in list(_HOUR_STAGE.keys()):
                if k != key:
                    _HOUR_STAGE.pop(k, None)

    def _patch_stage_vols_bt(self, payload: dict[str, Any] | None) -> None:
        """Fill missing 1H hours in trailing quote-vol on a stage payload."""
        if not isinstance(payload, dict) or not bool(payload.get("complete")):
            return
        if bool(payload.get("vols_bt_parity")):
            return
        hour_ts = int(payload.get("hour_ts") or 0)
        o_nh = dict(payload.get("o_nh") or {})
        vol_old = dict(payload.get("vol") or {})
        if hour_ts <= 0 or not o_nh:
            return
        t0 = time.time()
        min_vol = float(self.cfg.min_vol or 2e6)
        now_ms = int(datetime.now(BJ).timestamp() * 1000)
        h1_scale = _forming_h1_vol_scale(hour_ts, now_ms=now_ms)
        vols_bt = _trailing_quote_vol_24h_disk(
            hour_ts,
            list(o_nh.keys()),
            fill_gaps=True,
            scale_forming_h1=True,
            now_ms=now_ms,
        )
        n_fix = 0
        drop: list[str] = []
        vol_new: dict[str, float] = {}
        for inst in list(o_nh.keys()):
            old = float(vol_old.get(inst) or 0)
            neu = float(vols_bt.get(inst) or old)
            if abs(neu - old) > max(1.0, old * 1e-4):
                n_fix += 1
            if neu < min_vol:
                drop.append(inst)
                continue
            vol_new[inst] = neu
        for inst in drop:
            o_nh.pop(inst, None)
            form = payload.get("form_close")
            if isinstance(form, dict):
                form.pop(inst, None)
        payload["o_nh"] = o_nh
        payload["vol"] = {k: vol_new[k] for k in o_nh if k in vol_new}
        payload["vols_bt_parity"] = True
        payload["vols_h1_scaled"] = bool(h1_scale is not None)
        if h1_scale is not None:
            payload["vols_h1_scale"] = float(h1_scale)
        log.info(
            "BOARD stage vols BT-parity hour_ts=%s fixed=%d drop=%d n_ok=%d "
            "h1_scale=%s sec=%.2f",
            hour_ts,
            n_fix,
            len(drop),
            len(vol_new),
            f"{h1_scale:.4f}" if h1_scale is not None else "-",
            time.time() - t0,
        )

    def _wait_hour_stage(
        self, hour_ts: int, rank_h: int, *, timeout_sec: float = 2.0
    ) -> dict[str, Any] | None:
        t0 = time.time()
        key = self._hour_stage_key(hour_ts, rank_h)
        while time.time() - t0 < max(0.05, float(timeout_sec)):
            hit = self._peek_hour_stage(hour_ts, rank_h)
            if hit is not None:
                return hit
            with _HOUR_STAGE_LOCK:
                building = key in _HOUR_STAGE_BUILDING
            if not building:
                return self._peek_hour_stage(hour_ts, rank_h)
            time.sleep(0.05)
        return self._peek_hour_stage(hour_ts, rank_h)

    def _hour_stage_from_rows(
        self,
        rows_by: dict[str, list[list[str]]],
        *,
        hour_ts: int,
        rank_h: int,
        n_scan: int,
        n_got: int = 0,
        complete: bool = False,
    ) -> dict[str, Any]:
        rh = max(1, int(rank_h))
        prev = int(hour_ts) - rh * HOUR_MS
        vol_from = int(hour_ts) - DAY_MS
        min_vol = float(self.cfg.min_vol or 2e6)
        h1 = int(hour_ts) - HOUR_MS
        h1_scale = _forming_h1_vol_scale(int(hour_ts))
        o_nh: dict[str, float] = {}
        vol_m: dict[str, float] = {}
        form_c: dict[str, float] = {}
        for inst, rows in rows_by.items():
            by_ts: dict[int, list[str]] = {}
            for r in rows:
                try:
                    by_ts[int(float(r[0]))] = r
                except Exception:
                    continue
            r_prev = by_ts.get(prev)
            if not r_prev:
                continue
            try:
                o_prev = float(r_prev[1])
            except Exception:
                continue
            if o_prev <= 0:
                continue
            vol = 0.0
            t = vol_from
            while t < hour_ts:
                row = by_ts.get(t)
                if row:
                    qv = _quote_vol_row(row)
                    if h1_scale is not None and t == h1 and qv > 0:
                        qv *= h1_scale
                    vol += qv
                t += HOUR_MS
            if vol < min_vol:
                continue
            o_nh[inst] = o_prev
            vol_m[inst] = vol
            r_form = by_ts.get(h1)
            if r_form:
                try:
                    c = float(r_form[4])
                    if c > 0:
                        form_c[inst] = c
                except Exception:
                    pass
        out: dict[str, Any] = {
            "hour_ts": int(hour_ts),
            "rank_h": rh,
            "o_nh": o_nh,
            "vol": vol_m,
            "form_close": form_c,
            "n_scan": int(n_scan),
            "n_got": int(n_got),
            "complete": bool(complete) and int(n_got) >= int(n_scan) > 0,
            "staged_at": time.time(),
        }
        if h1_scale is not None:
            out["vols_h1_scaled"] = True
            out["vols_h1_scale"] = float(h1_scale)
        return out

    def _stash_1h_tip(self, inst: str, hour_ts: int, tip: list[list[str]]) -> None:
        """Keep a stage 1H tip in memory. Merge onto disk after the order."""
        if not tip:
            return
        inst_s = str(inst or "")
        if not inst_s:
            return
        hts = int(hour_ts or 0)
        with _HOUR_1H_TIP_LOCK:
            pending = getattr(self, "_1h_tip_pending", None)
            if not isinstance(pending, dict):
                pending = {}
                self._1h_tip_pending = pending
            pending[inst_s] = tip
            prev_h = int(getattr(self, "_1h_tip_pending_hour", 0) or 0)
            if hts > 0 and hts != prev_h:
                self._1h_tip_pending_hour = hts
                self._1h_tip_flush_started = False

    def _kick_1h_tip_flush_after_order(self) -> None:
        """Write staged 1H tips after the order, one file at a time."""
        with _HOUR_1H_TIP_LOCK:
            hour = int(getattr(self, "_1h_tip_pending_hour", 0) or 0)
            pending = getattr(self, "_1h_tip_pending", None)
            started = bool(getattr(self, "_1h_tip_flush_started", False))
            has = isinstance(pending, dict) and bool(pending)
        if hour <= 0 or not has or started:
            return
        if time.time() * 1000.0 < float(hour):
            return
        with _HOUR_1H_TIP_LOCK:
            if getattr(self, "_1h_tip_flush_started", False):
                return
            self._1h_tip_flush_started = True
        hour_hold = hour

        def _run() -> None:
            t0 = time.time()
            n_ok = 0
            n_all = 0
            idle = 0
            while time.time() - t0 < 600:
                with _HOUR_1H_TIP_LOCK:
                    pending_now = getattr(self, "_1h_tip_pending", None)
                    hour_now = int(getattr(self, "_1h_tip_pending_hour", 0) or 0)
                    if (
                        not isinstance(pending_now, dict)
                        or hour_now != hour_hold
                        or not pending_now
                    ):
                        item = None
                    else:
                        inst_k = next(iter(pending_now))
                        item = (inst_k, pending_now.pop(inst_k))
                if item is None:
                    idle += 1
                    if n_all > 0 and idle >= 15:
                        break
                    time.sleep(1.0)
                    continue
                idle = 0
                inst, tip = item
                n_all += 1
                try:
                    save_stored_candles(str(inst), "1H", tip or [])
                    n_ok += 1
                except Exception as e:
                    log.warning("1H tip flush %s: %s", inst, e)
                time.sleep(0.3)
            log.info(
                "1H tip flush after order n=%d/%d sec=%.1f",
                n_ok,
                n_all,
                time.time() - t0,
            )

        threading.Thread(
            target=_run, name="board-1h-tip-flush", daemon=True
        ).start()

    def _build_hour_stage_disk(
        self, hour_ts: int, *, rank_h: int
    ) -> dict[str, Any]:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from .history import panel_min_1h_bars
        from .runtime_limits import rank_max_workers

        hour_ts = int(hour_ts)
        rh = max(1, int(rank_h))
        min_bars = int(panel_min_1h_bars())
        insts = self._swap_universe_all()
        # One disk read per name. Before the hour, one tip of the still-forming
        # last bar (and any missing hours in the 24h window) is merged in memory.
        # That tip is not written here.
        h1 = hour_ts - HOUR_MS
        vol_from = hour_ts - DAY_MS
        now_ms = int(datetime.now(BJ).timestamp() * 1000)
        forming = now_ms < hour_ts
        workers = max(1, min(32, rank_max_workers()))
        n_scan = len(insts)

        def _one(inst: str) -> tuple[str, list[list[str]], bool]:
            try:
                stored = load_stored_candles(inst, "1H") or []
            except Exception:
                stored = []
            recent = _1h_rows_keep_recent(stored, need_ts=h1)
            by_ts: dict[int, int] = {}
            for r in recent:
                try:
                    by_ts[int(float(r[0]))] = 1
                except Exception:
                    continue
            miss = 0
            t = vol_from
            while t < hour_ts:
                if t not in by_ts:
                    miss += 1
                t += HOUR_MS
            have_h1 = h1 in by_ts
            if not (forming or (not have_h1) or miss > 0):
                return inst, recent, False
            limit = 8 if miss == 0 else min(48, max(8, miss + 8))
            tip: list[list[str]] = []
            try:
                tip = fetch_tip_candles(inst, "1H", limit=limit) or []
            except Exception:
                tip = []
            if not tip:
                return inst, recent, False
            self._stash_1h_tip(inst, hour_ts, tip)
            merged = _1h_rows_keep_recent(merge_by_ts(recent, tip), need_ts=h1)
            return inst, merged, True

        rows_by: dict[str, list[list[str]]] = {}
        n_got = 0
        n_tip = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_one, i) for i in insts]
            for fut in as_completed(futs):
                n_got += 1
                try:
                    inst, rows, tipped = fut.result()
                except Exception:
                    continue
                if tipped:
                    n_tip += 1
                if rows and len(rows) >= min_bars:
                    rows_by[inst] = rows
        out = self._hour_stage_from_rows(
            rows_by,
            hour_ts=hour_ts,
            rank_h=rh,
            n_scan=n_scan,
            n_got=n_got,
            complete=True,
        )
        out["n_tip"] = int(n_tip)
        out["vols_bt_parity"] = True
        return out

    def _rank_open_nh_1h_uncached(
        self,
        hour_ts: int,
        *,
        allow_tip: bool = True,
        max_workers: int | None = None,
        rank_h: int | None = None,
    ) -> dict[str, Any]:
        """BT-parity board_open_nh: open(H)/open(H-Nh), liquid Top250 by 1H USDT
        quote vol (sum of candle ``volCcyQuote``; not ticker volCcy24h*last).

        Same panel floor as BT ``load_panel_wide`` / ``panel_min_1h_bars`` — tip
        fetch may still refresh short files, but board membership requires the
        shared min bars so live freeze ≡ D-baseline BT maps.

        Current BJ hour: do **not** wait for REST to list the new 1H row.
        open(H) = candle open if present, else ticker last (close of H-1).
        Trailing vol still uses bars with ts < H (includes just-closed H-1).
        Set BOARD_1H_WAIT_NEW=1 for the old full-universe new-bar tip wait.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from .history import panel_min_1h_bars

        hour_ts = int(hour_ts)
        rh = max(
            1,
            int(
                rank_h
                if rank_h is not None
                else (getattr(self.cfg, "board_rank_h", 24) or 24)
            ),
        )
        prev = hour_ts - rh * HOUR_MS
        vol_from = hour_ts - DAY_MS
        min_vol = float(self.cfg.min_vol or 2e6)
        liquid_n = max(12, int(self.cfg.deny_universe_n or 250))
        min_bars = int(panel_min_1h_bars())
        insts = self._swap_universe_all()
        if not insts:
            return {"rets": {}, "vols": {}, "n_scan": 0, "n_ok": 0}

        try:
            cur_floor = int(bj_hour_floor_ms())
        except Exception:
            cur_floor = int(hour_ts)
        wait_new = _board_wait_new_1h_bar()
        live_cur = (not wait_new) and int(hour_ts) == int(cur_floor)
        ticker_last: dict[str, float] = {}
        if live_cur:
            try:
                ticker_last = dict(self._snap_px_tickers() or {})
            except Exception:
                ticker_last = dict(getattr(self, "_px_last", None) or {})
            staged = self._peek_hour_stage(hour_ts, rh)
            if staged is None:
                try:
                    self.ensure_next_hour_board_stage(rank_h=rh)
                except Exception:
                    pass
                wait_s = 15.0
                raw_w = (os.getenv("BOARD_1H_STAGE_WAIT") or "").strip()
                if raw_w:
                    try:
                        wait_s = max(1.0, min(60.0, float(raw_w)))
                    except Exception:
                        pass
                staged = self._wait_hour_stage(hour_ts, rh, timeout_sec=wait_s)
            if staged is not None:
                built = self._rank_from_hour_stage(
                    staged,
                    ticker_last,
                    hour_ts=hour_ts,
                    liquid_n=liquid_n,
                    min_vol=min_vol,
                )
                if _1h_rank_usable(built):
                    built["fill_px"] = dict(ticker_last)
                    log.info(
                        "BOARD 1H from pre-hour stage hour_ts=%s n_ok=%s open_src=%s",
                        hour_ts,
                        built.get("n_ok"),
                        built.get("open_src"),
                    )
                    return built
            key = self._hour_stage_key(hour_ts, rh)
            with _HOUR_STAGE_LOCK:
                still_staging = key in _HOUR_STAGE_BUILDING
            if still_staging:
                staged = self._wait_hour_stage(hour_ts, rh, timeout_sec=4.0)
                if staged is not None:
                    built = self._rank_from_hour_stage(
                        staged,
                        ticker_last,
                        hour_ts=hour_ts,
                        liquid_n=liquid_n,
                        min_vol=min_vol,
                    )
                    if _1h_rank_usable(built):
                        built["fill_px"] = dict(ticker_last)
                        log.info(
                            "BOARD 1H from in-flight stage hour_ts=%s n_ok=%s",
                            hour_ts,
                            built.get("n_ok"),
                        )
                        return built
                log.warning(
                    "BOARD 1H stage still running hour_ts=%s — skip second full scan",
                    hour_ts,
                )
                return {
                    "rets": {},
                    "vols": {},
                    "px": {},
                    "n_scan": len(insts),
                    "n_ok": 0,
                    "hour_ts": hour_ts,
                    "open_src": {
                        "1h_open": 0,
                        "t59": 0,
                        "h00": 0,
                        "ticker_last": 0,
                        "prev_close": 0,
                    },
                    "live_cur_no_wait_new": True,
                    "fill_px": dict(ticker_last),
                    "stage_blocked_rescan": True,
                }

        # Disk is ready if H-1 (just closed) is present; new H row is optional.
        load_need = int(hour_ts) if (wait_new or not live_cur) else int(hour_ts) - HOUR_MS
        load_tip = bool(allow_tip) and (wait_new or not live_cur)

        def _one(inst: str) -> tuple[str, list[list[str]]]:
            try:
                return inst, self._load_1h_rows_tip(
                    inst, need_ts=load_need, allow_tip=load_tip
                )
            except Exception:
                return inst, []

        rows_by: dict[str, list[list[str]]] = {}
        from .runtime_limits import rank_max_workers

        workers = int(max_workers) if max_workers is not None else rank_max_workers()
        workers = max(1, min(32, workers))
        log.info(
            "BOARD 1H open/open-%dh scan start n=%d workers=%d hour_ts=%s tip=%s live_cur=%s need_ts=%s min_bars=%d",
            rh,
            len(insts),
            workers,
            hour_ts,
            load_tip,
            live_cur,
            load_need,
            min_bars,
        )
        t_scan = time.time()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_one, i) for i in insts]
            for fut in as_completed(futs):
                inst, rows = fut.result()
                if rows and len(rows) >= min_bars:
                    rows_by[inst] = rows
        log.info(
            "BOARD 1H open-Nh scan done n_rows=%d/%d sec=%.1f workers=%d",
            len(rows_by),
            len(insts),
            time.time() - t_scan,
            workers,
        )

        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        opens: dict[str, float] = {}
        n_src: dict[str, int] = {
            "1h_open": 0,
            "t59": 0,
            "h00": 0,
            "ticker_last": 0,
            "prev_close": 0,
        }
        pre_px, bsrc = self._boundary_open_px(int(hour_ts))
        have_boundary = bsrc in {"t59", "h00", "miss"}

        def _accumulate() -> None:
            rets.clear()
            vols.clear()
            opens.clear()
            for k in n_src:
                n_src[k] = 0
            for inst, rows in rows_by.items():
                by_ts: dict[int, list[str]] = {}
                for r in rows:
                    try:
                        by_ts[int(float(r[0]))] = r
                    except Exception:
                        continue
                r_prev = by_ts.get(prev)
                if not r_prev:
                    continue
                try:
                    o_prev = float(r_prev[1])
                except Exception:
                    continue
                tl = ticker_last.get(inst)
                try:
                    pre_one = float(pre_px.get(inst) or 0) or None
                except Exception:
                    pre_one = None
                o_now, src = _hour_open_from_1h(
                    by_ts,
                    hour_ts,
                    ticker_last=None if have_boundary else tl,
                    pre_hour_last=pre_one if bsrc in {"t59", "h00"} else None,
                    prefer_pre=False,
                    pre_src=bsrc or "t59",
                )
                if o_now is None or o_now <= 0 or o_prev <= 0:
                    continue
                if src in n_src:
                    n_src[src] += 1
                vol = 0.0
                t = vol_from
                while t < hour_ts:
                    row = by_ts.get(t)
                    if row:
                        vol += _quote_vol_row(row)
                    t += HOUR_MS
                if vol < min_vol:
                    continue
                rets[inst] = o_now / o_prev - 1.0
                vols[inst] = vol
                opens[inst] = o_now

        _accumulate()
        # History holes only: tip H-1 / older bars, still do not wait for new H row.
        if live_cur and not _1h_rank_usable({"n_ok": len(rets)}) and bool(allow_tip):
            log.warning(
                "BOARD 1H local+ticker sparse n_ok=%s — tip gap-fill need_ts=%s (not new H)",
                len(rets),
                int(hour_ts) - HOUR_MS,
            )
            load_need = int(hour_ts) - HOUR_MS
            load_tip = True

            def _one_gap(inst: str) -> tuple[str, list[list[str]]]:
                try:
                    return inst, self._load_1h_rows_tip(
                        inst, need_ts=load_need, allow_tip=True
                    )
                except Exception:
                    return inst, []

            t_gap = time.time()
            rows_by = {}
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(_one_gap, i) for i in insts]
                for fut in as_completed(futs):
                    inst, rows = fut.result()
                    if rows and len(rows) >= min_bars:
                        rows_by[inst] = rows
            log.info(
                "BOARD 1H gap-fill scan n_rows=%d/%d sec=%.1f",
                len(rows_by),
                len(insts),
                time.time() - t_gap,
            )
            _accumulate()

        # Tip/truncated rows can miss hours inside [H-24h,H); align vols to disk/BT.
        # Hot-path uncached scan: disk-only (no ensure HTTP). Stage path refreshes
        # with fill_gaps in background before the hour.
        if vols:
            vols_bt = _trailing_quote_vol_24h_disk(
                int(hour_ts), list(vols.keys()), fill_gaps=False
            )
            n_fix = 0
            drop: list[str] = []
            for inst in list(vols.keys()):
                old = float(vols.get(inst) or 0)
                neu = float(vols_bt.get(inst) or old)
                if abs(neu - old) > max(1.0, old * 1e-4):
                    n_fix += 1
                if neu < min_vol:
                    drop.append(inst)
                    continue
                vols[inst] = neu
            for inst in drop:
                vols.pop(inst, None)
                rets.pop(inst, None)
                opens.pop(inst, None)
            if n_fix or drop:
                log.info(
                    "BOARD vols BT-parity scan hour_ts=%s fixed=%d drop=%d n_ok=%d",
                    int(hour_ts),
                    n_fix,
                    len(drop),
                    len(rets),
                )

        if liquid_n > 0 and len(vols) > liquid_n:
            keep = set(sorted(vols, key=vols.get, reverse=True)[:liquid_n])
            rets = {k: rets[k] for k in keep}
            vols = {k: vols[k] for k in keep}
            opens = {k: opens[k] for k in keep if k in opens}
        return {
            "rets": rets,
            "vols": vols,
            "px": opens,  # hour-open — freeze board display price
            "n_scan": len(insts),
            "n_ok": len(rets),
            "hour_ts": hour_ts,
            "open_src": dict(n_src),
            "live_cur_no_wait_new": bool(live_cur),
            "vols_bt_parity": True,
            "fill_px": dict(ticker_last) if ticker_last else {},
        }

    def _rank_hour_cache_key(
        self, hour_ts: int, rank_h: int | None = None
    ) -> str:
        rh = max(
            1,
            int(
                rank_h
                if rank_h is not None
                else (getattr(self.cfg, "board_rank_h", 24) or 24)
            ),
        )
        base = _bj_hour_key_from_ts(int(hour_ts))
        return f"{base}_r{rh}" if rh != 24 else base

    def _rank_open_nh_1h_peek(
        self, hour_ts: int, rank_h: int | None = None
    ) -> dict[str, Any] | None:
        hour_key = self._rank_hour_cache_key(hour_ts, rank_h=rank_h)
        with _OPEN_NH_1H_LOCK:
            hit = _OPEN_NH_1H_CACHE.get(hour_key)
            if hit is not None:
                if not _1h_rank_usable(hit):
                    # Drop sparse write-once poison so bg can rebuild.
                    _OPEN_NH_1H_CACHE.pop(hour_key, None)
                    hit = None
                else:
                    return hit
        return _hydrate_1h_cache(hour_key)

    def _rank_open_nh_1h_ensure_bg(
        self, hour_ts: int, rank_h: int | None = None
    ) -> None:
        """Kick a daemon build if this hour is not cached yet (non-blocking)."""
        hour_ts = int(hour_ts)
        hour_key = self._rank_hour_cache_key(hour_ts, rank_h=rank_h)
        with _OPEN_NH_1H_LOCK:
            hit = _OPEN_NH_1H_CACHE.get(hour_key)
            if hit is not None and _1h_rank_usable(hit):
                return
            if hit is not None and not _1h_rank_usable(hit):
                _OPEN_NH_1H_CACHE.pop(hour_key, None)
            if hour_key in _OPEN_NH_1H_BUILDING or hour_key in _OPEN_NH_1H_KICKED:
                return
            _OPEN_NH_1H_KICKED.add(hour_key)

        def _job() -> None:
            try:
                self._rank_open_nh_1h_at(hour_ts, rank_h=rank_h)
            except Exception as e:
                log.warning("bg 1H open-Nh rank hour=%s failed: %s", hour_key, e)
            finally:
                with _OPEN_NH_1H_LOCK:
                    _OPEN_NH_1H_KICKED.discard(hour_key)

        threading.Thread(
            target=_job, name=f"board-1h-{hour_key}", daemon=True
        ).start()
        log.info("BOARD 1H open-Nh bg kick hour=%s", hour_key)

    def _rank_live_from_stage(
        self, hour_ts: int, rank_h: int | None = None
    ) -> dict[str, Any] | None:
        """Rank from the pre-scan plus the boundary price. No second ticker pull."""
        if _board_wait_new_1h_bar():
            return None
        try:
            cur_floor = int(bj_hour_floor_ms())
        except Exception:
            return None
        if int(hour_ts) != int(cur_floor):
            return None
        rh = max(
            1,
            int(
                rank_h
                if rank_h is not None
                else (getattr(self.cfg, "board_rank_h", 24) or 24)
            ),
        )
        staged = self._peek_hour_stage(int(hour_ts), rh)
        if staged is None:
            return None
        deadline = time.time() + 2.5
        pre: dict[str, float] = {}
        bsrc = ""
        while True:
            pre, bsrc = self._boundary_open_px(int(hour_ts))
            if bsrc in {"t59", "h00", "miss"}:
                break
            if time.time() >= deadline:
                return None
            time.sleep(0.02)
        if bsrc not in {"t59", "h00"}:
            return None
        min_vol = float(self.cfg.min_vol or 2e6)
        liquid_n = max(12, int(self.cfg.deny_universe_n or 250))
        built = self._rank_from_hour_stage(
            staged,
            pre,
            hour_ts=int(hour_ts),
            liquid_n=liquid_n,
            min_vol=min_vol,
        )
        if not _1h_rank_usable(built):
            return None
        return built

    def _rank_open_nh_1h_at(
        self, hour_ts: int, rank_h: int | None = None
    ) -> dict[str, Any]:
        """Cached 1H open/open-Nh rank for an arbitrary BJ hour open timestamp."""
        hour_ts = int(hour_ts)
        hour_key = self._rank_hour_cache_key(hour_ts, rank_h=rank_h)
        fast = self._rank_live_from_stage(hour_ts, rank_h)
        if fast is not None:
            with _OPEN_NH_1H_LOCK:
                _OPEN_NH_1H_CACHE[hour_key] = fast
            self._queue_rank_disk(hour_key, fast, hour_ts)
            log.info(
                "BOARD 1H stage+boundary hour=%s n_ok=%s open_src=%s",
                hour_key,
                fast.get("n_ok"),
                fast.get("open_src"),
            )
            return fast
        building: threading.Event
        while True:
            with _OPEN_NH_1H_LOCK:
                hit = _OPEN_NH_1H_CACHE.get(hour_key)
                if hit is not None and _1h_rank_usable(hit):
                    return hit
                if hit is not None and not _1h_rank_usable(hit):
                    _OPEN_NH_1H_CACHE.pop(hour_key, None)
                cur = _OPEN_NH_1H_BUILDING.get(hour_key)
                if cur is None:
                    building = threading.Event()
                    _OPEN_NH_1H_BUILDING[hour_key] = building
                    owner = True
                else:
                    building = cur
                    owner = False
            if owner:
                break
            # Wait for owner. On long timeout, steal the slot (owner may be wedged)
            # so we do not spin forever; dual-build only in that rare case.
            if building.wait(timeout=300.0):
                continue
            with _OPEN_NH_1H_LOCK:
                hit = _OPEN_NH_1H_CACHE.get(hour_key)
                if hit is not None and _1h_rank_usable(hit):
                    return hit
                if _OPEN_NH_1H_BUILDING.get(hour_key) is building:
                    nxt = threading.Event()
                    _OPEN_NH_1H_BUILDING[hour_key] = nxt
                    building.set()
                    building = nxt
                    break
            continue
        # Owner path: prefer disk restore before full-market rebuild (EXE restart).
        disk = _load_1h_rank_disk(hour_key)
        if disk is not None and _1h_rank_usable(disk):
            with _OPEN_NH_1H_LOCK:
                _OPEN_NH_1H_CACHE[hour_key] = disk
                if _OPEN_NH_1H_BUILDING.get(hour_key) is building:
                    _OPEN_NH_1H_BUILDING.pop(hour_key, None)
                building.set()
            log.info(
                "BOARD 1H open-Nh from disk hour=%s n_ok=%s (skip rebuild)",
                hour_key,
                disk.get("n_ok"),
            )
            return disk
        # Cross-process singleflight: A and C share one HTTP tip-scan via disk.
        xlock: _1hBuildXLock | None = None
        try:
            peer, xlock = _wait_peer_1h_rank_or_xlock(hour_key, timeout_sec=420.0)
            if peer is not None and _1h_rank_usable(peer):
                with _OPEN_NH_1H_LOCK:
                    _OPEN_NH_1H_CACHE[hour_key] = peer
                    if _OPEN_NH_1H_BUILDING.get(hour_key) is building:
                        _OPEN_NH_1H_BUILDING.pop(hour_key, None)
                    building.set()
                log.info(
                    "BOARD 1H open-Nh from peer disk hour=%s n_ok=%s",
                    hour_key,
                    peer.get("n_ok"),
                )
                return peer
            t0 = time.time()
            try:
                built = self._rank_open_nh_1h_uncached(hour_ts, rank_h=rank_h)
                built["hour_key"] = hour_key
                built["rank_h"] = max(
                    1,
                    int(
                        rank_h
                        if rank_h is not None
                        else (getattr(self.cfg, "board_rank_h", 24) or 24)
                    ),
                )
                built["build_sec"] = round(time.time() - t0, 2)
            except Exception:
                with _OPEN_NH_1H_LOCK:
                    if _OPEN_NH_1H_BUILDING.get(hour_key) is building:
                        _OPEN_NH_1H_BUILDING.pop(hour_key, None)
                    building.set()
                raise
        finally:
            if xlock is not None:
                try:
                    xlock.release()
                except Exception:
                    pass
        usable = _1h_rank_usable(built)
        with _OPEN_NH_1H_LOCK:
            if usable:
                _OPEN_NH_1H_CACHE[hour_key] = built
            else:
                # Tip lag / disk miss 鈥?do not cache; allow later rebuild.
                log.warning(
                    "BOARD 1H open-Nh sparse hour=%s n_ok=%s 鈥?not cached, will retry",
                    hour_key,
                    built.get("n_ok"),
                )
            if _OPEN_NH_1H_BUILDING.get(hour_key) is building:
                _OPEN_NH_1H_BUILDING.pop(hour_key, None)
            building.set()
            if len(_OPEN_NH_1H_CACHE) > 6:
                for k in sorted(_OPEN_NH_1H_CACHE.keys())[:-4]:
                    _OPEN_NH_1H_CACHE.pop(k, None)
        if usable:
            self._queue_rank_disk(hour_key, built, hour_ts)
        log.info(
            "BOARD 1H open-Nh rank hour=%s scan=%s ok=%s build=%.1fs usable=%s live_cur=%s open_src=%s",
            hour_key,
            built.get("n_scan"),
            built.get("n_ok"),
            float(built.get("build_sec") or 0),
            usable,
            bool(built.get("live_cur_no_wait_new")),
            built.get("open_src"),
        )
        return built

    def _rank_open_nh_1h_cached(self) -> dict[str, Any]:
        _hk, hour_ts = _bj_hour_open_ms()
        return self._rank_open_nh_1h_at(hour_ts)

    # Legacy aliases (Nh was often 24; do not use in new code)
    _rank_open24_1h_at = _rank_open_nh_1h_at
    _rank_open24_1h_peek = _rank_open_nh_1h_peek
    _rank_open24_1h_ensure_bg = _rank_open_nh_1h_ensure_bg
    _rank_open24_1h_cached = _rank_open_nh_1h_cached
    _rank_open24_1h_uncached = _rank_open_nh_1h_uncached

    def _remember_px(self, px: dict[str, float] | None) -> dict[str, float]:
        """Merge fresh lasts into sticky cache; return cache鈭猣resh (holes filled)."""
        out = dict(self._px_last)
        for k, v in (px or {}).items():
            try:
                fv = float(v or 0)
            except Exception:
                continue
            if fv > 0:
                ik = str(k)
                out[ik] = fv
                self._px_last[ik] = fv
        return out

    def _snap_px_tickers(
        self, *, retries: int = 2, timeout: float = 8.0
    ) -> dict[str, float]:
        try:
            tickers = self._public_get(
                "/api/v5/market/tickers",
                {"instType": "SWAP"},
                retries=retries,
                timeout=timeout,
            ).get("data") or []
            fresh: dict[str, float] = {}
            for t in tickers:
                inst = str(t.get("instId") or "")
                if not inst.endswith("-USDT-SWAP"):
                    continue
                try:
                    last = float(t.get("last") or 0)
                except Exception:
                    continue
                if last > 0:
                    fresh[inst] = last
            if not fresh and self._px_last:
                log.warning(
                    "snap px empty 鈥?reuse last-seen n=%s",
                    len(self._px_last),
                )
                return dict(self._px_last)
            return self._remember_px(fresh)
        except Exception as e:
            if self._px_last:
                log.warning(
                    "snap px failed (%s) — reuse last-seen n=%s",
                    e,
                    len(self._px_last),
                )
                return dict(self._px_last)
            raise

    def _px_from_rank_or_tickers(self, rank: dict[str, Any] | None) -> dict[str, float]:
        """Hour freeze: reuse tickers already pulled for open(H). Skip a second HTTP."""
        fill = (rank or {}).get("fill_px") if isinstance(rank, dict) else None
        fresh: dict[str, float] = {}
        if isinstance(fill, dict):
            for k, v in fill.items():
                try:
                    fv = float(v or 0)
                except Exception:
                    continue
                if fv > 0:
                    fresh[str(k)] = fv
        if len(fresh) >= 20:
            return self._remember_px(fresh)
        try:
            _, hour_ts = _bj_hour_open_ms()
            px, src = self._px_reuse_boundary_or_cache(hour_ts, allow_http=True)
            if px:
                return px
        except Exception:
            pass
        try:
            return self._snap_px_tickers(retries=1, timeout=3.0)
        except Exception:
            if self._px_last:
                return dict(self._px_last)
            return fresh

    def _px_reuse_boundary_or_cache(
        self, hour_ts: int, *, allow_http: bool = True
    ) -> tuple[dict[str, float], str]:
        """Prefer t59/h00 for this hour; else dense ``_px_last``; else optional HTTP.

        Hour-open sticky fire must not pay a second full ``tickers?instType=SWAP``
        after the boundary pull already won.
        """
        hour_ts = int(hour_ts)
        pre, bsrc = self._boundary_open_px(hour_ts)
        if bsrc in {"t59", "h00"} and pre:
            return self._remember_px(pre), f"boundary_{bsrc}"
        if self._px_last and len(self._px_last) >= 50:
            return dict(self._px_last), "cache"
        if not allow_http:
            return (dict(self._px_last) if self._px_last else {}), "empty"
        try:
            return self._snap_px_tickers(), "http"
        except Exception:
            if self._px_last:
                return dict(self._px_last), "cache_after_http_fail"
            raise

    def _want_freeze_kind(self) -> str:
        return "1h" if bool(getattr(self.cfg, "board_rank_1h", False)) else "ticker"

    def _entry_freeze_ready(self, hour_key: str | None = None) -> bool:
        """True when current-hour entry freeze of the configured kind is installed."""
        if not bool(self.cfg.board_freeze_hour):
            return True
        hk = hour_key
        if not hk:
            hk, _ = _bj_hour_open_ms()
        fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
        return (
            self._rank_freeze_key == hk
            and bool(fr.get("rets"))
            and str(fr.get("kind") or "") == self._want_freeze_kind()
        )

    def wait_boundary_preinstall_freeze(
        self,
        hour_key: str,
        *,
        timeout_sec: float = 180.0,
    ) -> bool:
        """Block until t59/h00 preinstall freeze is ready. Never full-snap.

        User 2026-10-10: miss + late ticker must wait for boundary win → thin
        preinstall (14s) instead of hour-open full snap (28s).

        If thin prep already finished for this hour without a usable freeze
        (sparse / no stage), stop waiting — do not spin 180s. Next hour stages
        and freezes independently.
        """
        if not bool(self.cfg.board_freeze_hour):
            return True
        hk = str(hour_key or "")
        if not hk:
            return False
        if self._entry_freeze_ready(hk):
            return True
        try:
            _, hour_ts = _bj_hour_open_ms()
        except Exception:
            hour_ts = 0
        t0 = time.time()
        last_log = 0.0
        timeout_sec = max(5.0, float(timeout_sec))
        while time.time() - t0 < timeout_sec:
            try:
                if self._try_restore_entry_freeze(hk):
                    if self._entry_freeze_ready(hk):
                        log.info(
                            "BOARD wait preinstall ready hour=%s sec=%.2f",
                            hk,
                            time.time() - t0,
                        )
                        return True
            except Exception:
                pass
            px, src = self._boundary_open_px(int(hour_ts)) if hour_ts else ({}, "")
            thin_run = bool(getattr(self, "_thin_pre_running", False))
            div_run = bool(getattr(self, "_thin_div_running", False))
            fail_ts = int(getattr(self, "_thin_pre_fail_ts", 0) or 0)
            # Thin already concluded this hour cannot freeze — bail so the hour
            # can skip cleanly and the next :58 stage is not wedged behind waits.
            if (
                hour_ts
                and fail_ts == int(hour_ts)
                and not thin_run
                and src in {"t59", "h00", "miss"}
            ):
                log.warning(
                    "BOARD wait preinstall abort hour=%s thin_fail hour_ts=%s "
                    "sec=%.1f (sparse/no stage; next hour independent)",
                    hk,
                    hour_ts,
                    time.time() - t0,
                )
                return False
            now = time.time()
            if now - last_log >= 2.0:
                last_log = now
                log.info(
                    "BOARD wait preinstall hour=%s boundary=%s n_px=%d "
                    "thin_run=%s div_run=%s elapsed=%.1fs",
                    hk,
                    src or "-",
                    len(px or {}),
                    thin_run,
                    div_run,
                    now - t0,
                )
            time.sleep(0.05)
        log.warning(
            "BOARD wait preinstall timeout hour=%s sec=%.1f (no full snap)",
            hk,
            time.time() - t0,
        )
        try:
            self._try_restore_entry_freeze(hk)
        except Exception:
            pass
        return bool(self._entry_freeze_ready(hk))

    def _board_from_preinstall_fire(self) -> dict[str, Any] | None:
        """Hour-open fire board: promoted freeze + boundary/cache px only.

        No HTTP, no candle backfill. t59 preinstall + thin_pre already have the
        names; :00 only promotes and sends (parity with Oct 8 ~80ms path).
        """
        if not bool(self.cfg.board_freeze_hour):
            return None
        hour_key, hour_ts = _bj_hour_open_ms()
        if not self._entry_freeze_ready(hour_key):
            if not self._try_restore_entry_freeze(hour_key):
                return None
        if not self._entry_freeze_ready(hour_key):
            return None
        fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
        kind = str(fr.get("kind") or "")
        try:
            px, px_src = self._px_reuse_boundary_or_cache(
                int(hour_ts), allow_http=False
            )
        except Exception:
            px, px_src = {}, "empty"
        if not px:
            px = {
                str(a): float(b)
                for a, b in dict(fr.get("px") or {}).items()
                if float(b or 0) > 0
            }
            px_src = "freeze_px"
        if not px and self._px_last:
            px, px_src = dict(self._px_last), "cache"
        if not px:
            return None
        if px_src.startswith("boundary_"):
            log.info(
                "preinstall fire px reuse %s n=%s (skip full SWAP tickers)",
                px_src,
                len(px),
            )
        return {
            "rets": dict(fr.get("rets") or {}),
            "vols": dict(fr.get("vols") or {}),
            "px": px,
            "open_px": dict(fr.get("px") or {}),
            "source": f"preinstall_fire+{px_src}",
            "freeze_kind": kind,
            "rank_pending_1h": False,
            "n_ok": len(fr.get("rets") or {}),
            "hour_ts": int(hour_ts),
            "rank_meta": {"hour_key": hour_key, "provisional": False},
        }

    def _board_from_sticky_freeze(self) -> dict[str, Any] | None:
        """Reuse installed hour freeze; refresh fill px only (no re-rank / no Top250).

        Mid-hour polls must not rebuild last/open24h — that wastes CPU and used to
        overwrite sticky freeze via multi sync.

        Hour-open with wave pending: use ``_board_from_preinstall_fire`` (no HTTP).
        Restart: memory is empty → restore write-once disk first, then sticky+px.
        """
        if not bool(self.cfg.board_freeze_hour):
            return None
        hour_key, hour_ts = _bj_hour_open_ms()
        if not self._entry_freeze_ready(hour_key):
            # Disk is source of truth for the hour — never leave restore to a later snap.
            if not self._try_restore_entry_freeze(hour_key):
                return None
        if not self._entry_freeze_ready(hour_key):
            return None
        # :00 fire — preinstall only, never candle/HTTP backfill on the order path.
        if self._bj01_wave_pending():
            hit = self._board_from_preinstall_fire()
            if hit is not None:
                return hit
        fr = self._rank_freeze or {}
        kind = str(fr.get("kind") or "")
        try:
            # Backfill sticky freeze display px (1H hour open) if older disk lacked it.
            _ensure_entry_freeze_px(
                fr,
                hour_key=hour_key,
                hour_ts=int(hour_ts),
                kind=kind,
                allow_http=not self._bj01_wave_pending(),
            )
            self._rank_freeze = fr
        except Exception:
            pass
        try:
            px, px_src = self._px_reuse_boundary_or_cache(int(hour_ts), allow_http=True)
        except Exception as e:
            if self._px_last:
                log.warning("sticky freeze px snap failed, use last-seen: %s", e)
                px, px_src = dict(self._px_last), "cache_after_http_fail"
            else:
                log.warning("sticky freeze px snap failed: %s", e)
                return None
        if not px:
            log.warning("sticky freeze px empty hour=%s", hour_key)
            return None
        if px_src.startswith("boundary_"):
            log.info(
                "sticky freeze px reuse %s n=%s (skip full SWAP tickers)",
                px_src,
                len(px),
            )
        return {
            "rets": dict(fr.get("rets") or {}),
            "vols": dict(fr.get("vols") or {}),
            "px": px,
            "open_px": dict(fr.get("px") or {}),
            "source": f"sticky_freeze+{px_src}",
            "freeze_kind": kind,
            "rank_pending_1h": False,
            "n_ok": len(fr.get("rets") or {}),
            # Needed so shared-plan thin wait / bj01_entry_board match t59 pre.
            "hour_ts": int(hour_ts),
            "rank_meta": {"hour_key": hour_key, "provisional": False},
        }

    def _snap_board_fast(self) -> dict[str, Any]:
        """Full USDT-SWAP ticker board: last/open24h.

        Scan **all** live USDT-SWAP (no liquid-TopN prefilter), gate min_vol on
        USDT 成交额 ≈ volCcy24h×mid(open24h,last), then keep Top250 by that quote vol.
        Ranking/Top5 run on this pool; fill px stays ticker last.
        """
        tickers = self._public_get(
            "/api/v5/market/tickers",
            {"instType": "SWAP"},
            retries=2,
            timeout=8.0,
        ).get("data") or []
        min_vol = float(self.cfg.min_vol or 2e6)
        liquid_n = max(12, int(self.cfg.deny_universe_n or 250))
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        px: dict[str, float] = {}
        n_scan = 0
        for t in tickers:
            inst = str(t.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            base = inst.split("-")[0]
            if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")):
                continue
            n_scan += 1
            try:
                last = float(t.get("last") or 0)
                open24 = float(t.get("open24h") or t.get("sodUtc0") or 0)
                vol = _ticker_quote_vol_usdt(t)
            except Exception:
                continue
            # Keep last for fills even if below min_vol / later Top250 truncate.
            if last > 0:
                px[inst] = last
            if last <= 0 or open24 <= 0 or vol < min_vol:
                continue
            rets[inst] = last / open24 - 1.0
            vols[inst] = vol
        if liquid_n > 0 and len(vols) > liquid_n:
            keep = set(sorted(vols, key=vols.get, reverse=True)[:liquid_n])
            rets = {k: rets[k] for k in keep}
            vols = {k: vols[k] for k in keep}
            # Do not drop px for non-Top250 — freeze picks still need fill last.
        px = self._remember_px(px)
        hour_key, _ = _bj_hour_open_ms()
        return {
            "rets": rets,
            "vols": vols,
            "px": px,
            "source": "tickers_open24_full",
            "n_scan": n_scan,
            "n_ok": len(rets),
            "rank_meta": {"hour_key": hour_key, "provisional": False},
        }

    def _snap_board(self, *, fast: bool = False) -> dict[str, Any]:
        """Build live board.

        board_rank_1h=True (F default with anytime/freeze): BT then-liquidity
        Top250 — full USDT-SWAP → trailing 1H quote-vol Top250 → open/open-Nh
        rank; fill px from ticker last. Default live: this tick **blocks** on
        ``_rank_open_nh_1h_at`` (pre-staged local 1H + ticker last) so hour-open
        entries fire immediately — not ``pending_1h`` + 30s poll. Old REST wait
        (``BOARD_1H_WAIT_NEW=1``) still returns empty rets until the new 1H row.

        board_rank_1h=False (legacy): ticker last/open24h → min_vol → Top250.

        If this hour's entry freeze already exists on disk/memory, return sticky
        (px-only) — never rebake ranks mid-hour after restart.
        """
        if bool(self.cfg.board_freeze_hour) and not bool(fast):
            hour_key, _ = _bj_hour_open_ms()
            sticky = self._board_from_sticky_freeze()
            if sticky is not None:
                log.info(
                    "BOARD snap skip rebake hour=%s kind=%s n_rets=%d (disk/memory freeze)",
                    hour_key,
                    sticky.get("freeze_kind"),
                    len(sticky.get("rets") or {}),
                )
                return sticky
        if bool(getattr(self.cfg, "board_rank_1h", False)) and not bool(fast):
            hour_key, hour_ts = _bj_hour_open_ms()
            rank = self._rank_open_nh_1h_peek(hour_ts)
            wait_new = _board_wait_new_1h_bar()
            # Hour-open: bake now (stage + ticker last is seconds). Peek+bg left
            # wait_freeze until the next 30s poll — that misses BT :00 entries.
            if rank is None and (not wait_new or _board_1h_block_wait()):
                try:
                    got = self._rank_open_nh_1h_at(hour_ts)
                    rank = got if _1h_rank_usable(got) else None
                except Exception as e:
                    log.warning("BOARD snap 1H at hour=%s: %s", hour_key, e)
                    rank = None
            if rank is None:
                self._rank_open_nh_1h_ensure_bg(hour_ts)
                # Warm prev hour for displace without blocking entries.
                self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                cur_key, cur_ts = _bj_hour_open_ms()
                if cur_key != hour_key:
                    log.warning(
                        "BOARD snap hour rolled %s → %s while pending 1H; retarget",
                        hour_key,
                        cur_key,
                    )
                    hour_key, hour_ts = cur_key, cur_ts
                    self._rank_open_nh_1h_ensure_bg(hour_ts)
                    self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                try:
                    px, _ = self._px_reuse_boundary_or_cache(
                        int(hour_ts), allow_http=True
                    )
                except Exception:
                    px = dict(self._px_last) if self._px_last else {}
                log.info(
                    "BOARD pending 1H hour=%s (no provisional ticker display)",
                    hour_key,
                )
                return {
                    "rets": {},
                    "vols": {},
                    "px": px,
                    "source": "pending_1h",
                    "rank_pending_1h": True,
                    "deny_filter": bool(self.cfg.deny_skip_enabled),
                    "rank_meta": {
                        "hour_key": hour_key,
                        "provisional": False,
                        "pending_1h": True,
                    },
                }
            px = self._px_from_rank_or_tickers(rank)
            # Never publish previous-hour 1H as the current freeze if clock rolled
            # during px fetch / long tip (next hour open only exists after :00).
            cur_key, cur_ts = _bj_hour_open_ms()
            if cur_key != hour_key:
                log.warning(
                    "BOARD snap hour rolled %s → %s; drop stale 1H, wait new open",
                    hour_key,
                    cur_key,
                )
                self._rank_open_nh_1h_ensure_bg(cur_ts)
                self._rank_open_nh_1h_ensure_bg(int(cur_ts) - HOUR_MS)
                try:
                    px, _ = self._px_reuse_boundary_or_cache(
                        int(cur_ts), allow_http=True
                    )
                except Exception:
                    px = dict(self._px_last) if self._px_last else {}
                return {
                    "rets": {},
                    "vols": {},
                    "px": px,
                    "source": "pending_1h",
                    "rank_pending_1h": True,
                    "deny_filter": bool(self.cfg.deny_skip_enabled),
                    "rank_meta": {
                        "hour_key": cur_key,
                        "provisional": False,
                        "pending_1h": True,
                    },
                }
            return {
                "rets": dict(rank.get("rets") or {}),
                "vols": dict(rank.get("vols") or {}),
                "px": px,  # live last — fills only
                "open_px": {
                    str(k): float(v)
                    for k, v in dict(rank.get("px") or {}).items()
                    if float(v or 0) > 0
                },  # hour open — freeze board display
                "source": "1h_open_nh+live_px",
                "rank_pending_1h": False,
                "rank_meta": {
                    "n_scan": rank.get("n_scan"),
                    "n_ok": rank.get("n_ok"),
                    "hour_key": hour_key,
                    "provisional": False,
                },
                "deny_filter": bool(self.cfg.deny_skip_enabled),
            }
        # Legacy ticker board only when board_rank_1h is off (not F BT Top250).
        use_ticker = (
            bool(fast)
            or (
                not bool(getattr(self.cfg, "board_rank_1h", False))
                and (
                    bool(self.cfg.anytime_board)
                    or bool(self.cfg.deny_skip_enabled)
                )
            )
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
                    self._public_get("/api/v5/market/tickers", {"instType": "SWAP"}).get(
                        "data"
                    )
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
                c_prev = float(rows[-25][4])
                if c_prev <= 0 or c_now <= 0:
                    continue
                tk = tmap.get(inst) or {}
                last = float(tk.get("last") or c_now)
                vol = _ticker_quote_vol_usdt(tk) if tk else 0.0
                if last <= 0:
                    continue
                px[inst] = last
                if vol < float(self.cfg.min_vol or 2e6):
                    continue
                rets[inst] = c_now / c_prev - 1.0
                vols[inst] = vol
            except Exception:
                continue
        px = self._remember_px(px)
        hour_key, _ = _bj_hour_open_ms()
        return {
            "rets": rets,
            "vols": vols,
            "px": px,
            "source": "candles_1h_open_nh",
            "n_ok": len(rets),
            "rank_meta": {"hour_key": hour_key, "provisional": False},
            "deny_filter": bool(self.cfg.deny_skip_enabled),
        }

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
            # current_period: fundingRate 鈫?fundingTime (nextFundingRate usually blank)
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
            # Confirm long side gone before dropping hedge protection.
            # If exchange already flat, treat as success even when close API errored
            # (e.g. "position not exist") 鈥?otherwise phantom hedges stick forever.
            try:
                expos = self._swap_exposures().get(inst_id) or {}
                long_left = float(expos.get("long") or 0)
                if long_left > 1e-9:
                    flat = False
                    log.warning(
                        "funding hedge %s long still open after close 鈥?keep record",
                        inst_id,
                    )
                else:
                    flat = True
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
                    "funding hedge boost lever %s %.0fx -> %.0fx avail=%.2f need=%.2f",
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
                "sz": self._fmt_sz(inst_id, float(sz)),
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
        now = time.time()
        shorts: dict[str, float] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if inst:
                shorts[inst] = shorts.get(inst, 0.0) + float(leg.get("sz") or 0)

        # Always allow unwind of leftover hedges (incl. after disable).
        for inst in list(self.state.funding_hedges or {}):
            row = self.state.funding_hedges.get(inst) or {}
            settle = float(row.get("settle_ts") or 0)
            short_left = float(shorts.get(inst) or 0)
            if not bool(self.cfg.funding_hedge_enabled):
                self._unwind_funding_hedge(inst, reason="hedge_disabled")
                continue
            if short_left <= 1e-9 or (settle > 0 and now >= settle + 12):
                self._unwind_funding_hedge(
                    inst, reason="no_short" if short_left <= 1e-9 else "settled"
                )

        if not bool(self.cfg.funding_hedge_enabled):
            # Persist clears even when all hedges unwound (empty dict).
            self._save_state()
            return
        if self._pos_mode != "long_short_mode" and not self.cfg.dry_run:
            return
        lead = float(self.cfg.funding_hedge_lead_sec or 180)
        thr = float(self.cfg.funding_hedge_max_rate)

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
            # Window: (3s, lead] before settle 鈥?allow down to last few seconds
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

    def _board_level_gates(
        self, board: dict[str, Any], *, long_board: bool = False
    ) -> dict[str, Any]:
        """Board-wide gates that block *all* entries when failing."""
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
        top_all_ok = True
        top_all_vals: list[float] = []
        top_all_need = ""
        if (
            not long_board
            and bool(self.cfg.require_top_n_all_abs)
            and elig_ok
        ):
            need = max(1, int(self.cfg.top_n))
            thr = float(self.cfg.min_abs_ret)
            ranked = sorted(rets.items(), key=lambda x: x[1])[:need]
            top_all_vals = [float(rr) for _, rr in ranked]
            ""
            top_all_ok = len(ranked) >= need and all(rr <= -thr for rr in top_all_vals)
        return {
            "elig": {"ok": elig_ok, "value": n, "need": "鈮?"},
            "dispersion": {
                "ok": disp_ok,
                "value": disp,
                "need": "recovered",
            },
            "btc": {
                "ok": btc_ok,
                "value": btc,
                "need": "鍏佽涓婃定" if not self.cfg.skip_btc_up else "BTC娑ㄥ箙鈮?%",
                "enabled": bool(self.cfg.skip_btc_up),
            },
            "top_n_all_abs": {
                "ok": top_all_ok,
                "value": top_all_vals,
                "need": top_all_need or "鍏抽棴",
                "label": "鍓嶄笁璺屽箙",
                "enabled": bool(self.cfg.require_top_n_all_abs) and not long_board,
            },
            "ok": bool(elig_ok and disp_ok and btc_ok and top_all_ok),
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
        deny = self._deny_set()
        max_abs = self._eff_max_abs()
        now_ms = int(time.time() * 1000)
        min_age_on = float(self.cfg.min_list_age_days or 0) > 0
        # 有效名次：跳过 deny / 新币未满龄 / |r|≥max 后再计 TopN 坑
        eff_rank = 0
        found = False
        ordered = sorted((rets or {}).items(), key=lambda x: x[1])
        for cand, crr in ordered:
            if cand in deny:
                continue
            if min_age_on and self._inst_too_young(str(cand), now_ms):
                continue
            try:
                if abs(float(crr)) >= max_abs:
                    continue
            except Exception:
                continue
            if cand == inst:
                found = True
                break
            eff_rank += 1
        if not found:
            eff_rank = rank
        if walk:
            checks["top_pool"] = {
                "ok": True,
                "value": rank + 1,
                "need": "walk-down 全池",
                "label": "recovered",
            }
        else:
            checks["top_pool"] = {
                "ok": eff_rank < need,
                "value": eff_rank + 1,
                "need": f"Top{need}(deny/新币/≥max%顺延后计坑)",
                "label": "Top",
            }
        in_deny = inst in deny
        checks["deny"] = {
            "ok": not in_deny,
            "value": "recovered",
            "need": "不在deny",
            "label": "deny",
        }
        young = bool(min_age_on and self._inst_too_young(inst, now_ms))
        checks["list_age"] = {
            "ok": not young,
            "value": "recovered",
            "need": "recovered",
            "label": "新币",
            "enabled": min_age_on,
        }
        ar = abs(float(rr)) if rr is not None else 0.0
        abs_ok = (
            rr is not None
            and ar >= float(self.cfg.min_abs_ret)
            and ar < max_abs
            and float(rr) < 0  # short legs only from losers
        )
        cap_label = (
            "off"
            if max_abs >= 1e8
            else f"{self.cfg.max_abs_ret*100:.0f}%"
        )
        checks["abs_ret"] = {
            "ok": abs_ok,
            "value": float(rr) if rr is not None else None,
            "need": f"|r|∈[{self.cfg.min_abs_ret*100:.0f}%,{cap_label})",
            "label": "|r|",
        }
        vol = float(vols.get(inst) or 0)
        vol_ok = vol >= float(self.cfg.min_vol)
        checks["vol"] = {
            "ok": vol_ok,
            "value": vol,
            "need": "recovered",
            "label": "vol",
        }
        checks["px"] = {
            "ok": float(px.get(inst) or 0) > 0,
            "value": px.get(inst),
            "need": "鏈変环",
            "label": "recovered",
        }
        if self.cfg.funding_filter_enabled:
            cache = funding_cache if funding_cache is not None else {}
            if inst not in cache:
                cache[inst] = self._funding_rate(inst)
            fr = cache[inst]
            if fr is None:
                fr_ok = False
                fr_note = "璧勯噾璐规湭鐭?"
            else:
                fr_ok = fr >= float(self.cfg.funding_min_rate)
                fr_note = f"{fr:.4%}"
            checks["funding"] = {
                "ok": fr_ok,
                "value": fr,
                "need": "recovered",
                "label": "recovered",
                "note": fr_note,
            }
        else:
            checks["funding"] = {
                "ok": True,
                "value": None,
                "need": "鍏抽棴",
                "label": "recovered",
                "enabled": False,
            }
        fail = [k for k, c in checks.items() if not c.get("ok")]
        return {
            "rank": rank + 1,
            "checks": checks,
            "pass": len(fail) == 0,
            "fail": fail,
        }

    def _log_ticker_vs_1h_freeze(
        self,
        *,
        hour_key: str,
        ticker_rets: dict[str, float],
        h1_rets: dict[str, float],
    ) -> None:
        """Compare provisional ticker freeze vs 1H open-Nh freeze (TopN short losers)."""
        top_n = max(1, int(self.cfg.top_n))
        t_top = raw_board_top_n(ticker_rets, top_n=top_n, long_board=False)
        h_top = raw_board_top_n(h1_rets, top_n=top_n, long_board=False)
        t_set, h_set = set(t_top), set(h_top)
        overlap = [x for x in t_top if x in h_set]
        only_t = [x for x in t_top if x not in h_set]
        only_h = [x for x in h_top if x not in t_set]
        same = t_top == h_top
        # Compact ret print for TopN (base symbol + pct)
        def _fmt(insts: list[str], rets: dict[str, float]) -> str:
            parts = []
            for i, inst in enumerate(insts, 1):
                base = inst.split("-")[0]
                r = rets.get(inst)
                if r is None:
                    parts.append(f"{i}:{base}=?")
                else:
                    parts.append(f"{i}:{base}={r*100:.1f}%")
            return " ".join(parts)

        log.info(
            "BOARD FREEZE COMPARE hour=%s same_top=%s overlap=%d/%d "
            "only_ticker=%s only_1h=%s | ticker[%s] | 1h[%s]",
            hour_key,
            same,
            len(overlap),
            top_n,
            [x.split("-")[0] for x in only_t] or "-",
            [x.split("-")[0] for x in only_h] or "-",
            _fmt(t_top, ticker_rets),
            _fmt(h_top, h1_rets),
        )

    def _entry_board(self, live: dict[str, Any]) -> dict[str, Any]:
        """Optionally freeze rets/vols at BJ hour open; keep live px for fills.

        Default (board_rank_1h=False): freeze **full-universe ticker**
        last/open24h at hour open — sticky for the whole hour (no mid-hour re-rank).

        Legacy (board_rank_1h=True): entry freeze from BT-parity 1H open-Nh;
        until 1H is ready, publish empty board (no ticker provisional display).
        """
        if not bool(self.cfg.board_freeze_hour):
            return live
        use_1h_rank = bool(getattr(self.cfg, "board_rank_1h", False))
        hour_key, _ = _bj_hour_open_ms()
        if self._rank_freeze_key and self._rank_freeze_key != hour_key:
            # Hour roll: stash ending freeze for displace (ticker mode).
            if (
                not use_1h_rank
                and isinstance(self._rank_freeze, dict)
                and (self._rank_freeze or {}).get("rets")
            ):
                try:
                    self._board_prev_hour = self._board_snap_meta(
                        {
                            "rets": dict((self._rank_freeze or {}).get("rets") or {}),
                            "vols": dict((self._rank_freeze or {}).get("vols") or {}),
                        },
                        long_board=False,
                    )
                    self._board_prev_hour["kind"] = "ticker"
                except Exception:
                    pass
            # New hour: drop prior entry freeze + any leftover ticker preview.
            self._rank_freeze_ticker = None
            self._rank_freeze = None
            self._rank_freeze_key = ""
        live_rets = dict(live.get("rets") or {})
        final_1h = _board_is_final_1h(live)
        live_hk = _board_rank_hour_key(live)
        # Reject cross-hour stale 1H snaps (shared board taken before :00).
        if final_1h and live_hk and live_hk != hour_key:
            log.warning(
                "BOARD FREEZE reject stale 1h snap hour=%s want=%s source=%s",
                live_hk,
                hour_key,
                live.get("source"),
            )
            final_1h = False
            live_rets = {}

        have_freeze = (
            self._rank_freeze_key == hour_key
            and isinstance(self._rank_freeze, dict)
            and bool(self._rank_freeze.get("rets"))
        )
        freeze_kind = str((self._rank_freeze or {}).get("kind") or "") if have_freeze else ""

        # Restart mid-hour: memory empty but disk has same-hour freeze → restore first.
        if not have_freeze:
            if self._try_restore_entry_freeze(hour_key):
                have_freeze = (
                    self._rank_freeze_key == hour_key
                    and isinstance(self._rank_freeze, dict)
                    and bool(self._rank_freeze.get("rets"))
                )
                freeze_kind = (
                    str((self._rank_freeze or {}).get("kind") or "") if have_freeze else ""
                )

        # Sticky ticker freeze (entry mode): keep for whole hour; only refresh px.
        if have_freeze and freeze_kind == "ticker" and not use_1h_rank:
            fr = self._rank_freeze or {}
            out = dict(live)
            out["rets"] = dict(fr.get("rets") or {})
            out["vols"] = dict(fr.get("vols") or {})
            out["px"] = self._remember_px(dict(live.get("px") or {}))
            out["source"] = "frozen_hour_rank+live_px"
            out["live_source"] = live.get("source")
            out["rank_pending_1h"] = False
            out["freeze_kind"] = "ticker"
            out["rank_meta"] = {
                **dict(live.get("rank_meta") or {}),
                "hour_key": hour_key,
                "provisional": False,
            }
            return out

        # Ticker mode must never keep a leftover 1H (or empty-kind) entry freeze.
        if have_freeze and not use_1h_rank and freeze_kind != "ticker":
            log.warning(
                "BOARD FREEZE drop stale kind=%s hour=%s (want ticker)",
                freeze_kind or "-",
                hour_key,
            )
            self._rank_freeze = None
            self._rank_freeze_key = ""
            have_freeze = False
            freeze_kind = ""

        # 1H-rank mode: drop accidental ticker-as-entry-freeze (no provisional display).
        if have_freeze and freeze_kind == "ticker" and use_1h_rank:
            self._rank_freeze_ticker = None
            self._rank_freeze = None
            self._rank_freeze_key = ""
            have_freeze = False
            freeze_kind = ""

        # Upgrade: 1H ready becomes the only entry freeze (1H-rank mode).
        if use_1h_rank and final_1h and live_rets and (not live_hk or live_hk == hour_key):
            if not have_freeze or freeze_kind != "1h":
                self._rank_freeze_ticker = None
                self._rank_freeze_key = hour_key
                freeze_px = _freeze_px_snapshot(live, kind="1h")
                if not freeze_px:
                    freeze_px = _memory_rank_px(hour_key)
                pending_wave = self._bj01_wave_pending()
                if not freeze_px and not pending_wave:
                    freeze_px = _hour_open_px_from_candles(
                        int(_bj_hour_open_ms()[1]), live_rets
                    )
                self._rank_freeze = {
                    "rets": live_rets,
                    "vols": dict(live.get("vols") or {}),
                    "px": freeze_px,
                    "kind": "1h",
                }
                hk_s = str(hour_key)
                rets_d = dict(live_rets)
                vols_d = dict(live.get("vols") or {})
                if pending_wave:
                    self._defer_after_order(
                        lambda hk=hk_s, rets=rets_d, vols=vols_d: self._save_freeze_from_memory(
                            hk, kind="1h", rets=rets, vols=vols
                        )
                    )
                else:
                    try:
                        _save_entry_freeze_disk(
                            hour_key,
                            kind="1h",
                            rets=rets_d,
                            vols=vols_d,
                            px=freeze_px,
                        )
                    except Exception:
                        pass
                log.info(
                    "BOARD FREEZE hour=%s n_rets=%d kind=1h n_px=%d source=%s",
                    hour_key,
                    len(live_rets),
                    len(freeze_px),
                    live.get("source"),
                )
            else:
                # Already installed — still backfill px if older stamp lacked it.
                try:
                    _ensure_entry_freeze_px(
                        self._rank_freeze or {},
                        hour_key=hour_key,
                        hour_ts=int(_bj_hour_open_ms()[1]),
                        kind="1h",
                        open_px=dict(live.get("open_px") or {}),
                        allow_http=not self._bj01_wave_pending(),
                    )
                except Exception:
                    pass
            fr = self._rank_freeze or {}
            out = dict(live)
            out["rets"] = dict(fr.get("rets") or {})
            out["vols"] = dict(fr.get("vols") or {})
            out["px"] = self._remember_px(dict(live.get("px") or {}))
            out["source"] = "frozen_hour_rank+live_px"
            out["live_source"] = live.get("source")
            out["rank_pending_1h"] = False
            out["freeze_kind"] = "1h"
            out["rank_meta"] = {
                **dict(live.get("rank_meta") or {}),
                "hour_key": hour_key,
                "provisional": False,
            }
            return out

        # Already have 1H freeze this hour → keep freeze, refresh px only (1H-rank only).
        if use_1h_rank and have_freeze and freeze_kind == "1h":
            fr = self._rank_freeze or {}
            try:
                _ensure_entry_freeze_px(
                    fr,
                    hour_key=hour_key,
                    hour_ts=int(_bj_hour_open_ms()[1]),
                    kind="1h",
                    open_px=dict(live.get("open_px") or {}),
                    allow_http=not self._bj01_wave_pending(),
                )
                self._rank_freeze = fr
            except Exception:
                pass
            out = dict(live)
            out["rets"] = dict(fr.get("rets") or {})
            out["vols"] = dict(fr.get("vols") or {})
            out["px"] = self._remember_px(dict(live.get("px") or {}))
            out["source"] = "frozen_hour_rank+live_px"
            out["live_source"] = live.get("source")
            out["rank_pending_1h"] = False
            out["freeze_kind"] = "1h"
            return out

        # No entry freeze yet this hour.
        if live_rets and not final_1h:
            if use_1h_rank:
                # Wait for 1H — do not publish / display ticker provisional board.
                self._rank_freeze_ticker = None
                out = dict(live)
                out["rets"] = {}
                out["vols"] = {}
                out["rank_pending_1h"] = True
                out["freeze_kind"] = "pending_1h"
                out["rank_meta"] = {
                    **dict(live.get("rank_meta") or {}),
                    "hour_key": hour_key,
                    "provisional": False,
                    "pending_1h": True,
                }
                return out
            # Ticker entry freeze: install once at first snap of the hour.
            # Never re-stamp mid-hour if a same-hour freeze somehow still exists.
            if (
                self._rank_freeze_key == hour_key
                and isinstance(self._rank_freeze, dict)
                and (self._rank_freeze or {}).get("rets")
                and str((self._rank_freeze or {}).get("kind") or "") == "ticker"
            ):
                fr = self._rank_freeze
                out = dict(live)
                out["rets"] = dict(fr.get("rets") or {})
                out["vols"] = dict(fr.get("vols") or {})
                out["px"] = self._remember_px(dict(live.get("px") or {}))
                out["source"] = "frozen_hour_rank+live_px"
                out["live_source"] = live.get("source")
                out["rank_pending_1h"] = False
                out["freeze_kind"] = "ticker"
                out["rank_meta"] = {
                    **dict(live.get("rank_meta") or {}),
                    "hour_key": hour_key,
                    "provisional": False,
                }
                return out
            # Last chance: disk / hour_snap before baking a mid-hour live snap.
            if self._try_restore_entry_freeze(hour_key):
                fr = self._rank_freeze or {}
                out = dict(live)
                out["rets"] = dict(fr.get("rets") or {})
                out["vols"] = dict(fr.get("vols") or {})
                out["px"] = self._remember_px(dict(live.get("px") or {}))
                out["source"] = "frozen_hour_rank+live_px"
                out["live_source"] = live.get("source")
                out["rank_pending_1h"] = False
                out["freeze_kind"] = "ticker"
                out["rank_meta"] = {
                    **dict(live.get("rank_meta") or {}),
                    "hour_key": hour_key,
                    "provisional": False,
                }
                return out
            # Refuse rebake if write-once file exists but restore failed (corrupt?).
            disk_path = _entry_freeze_disk_path(hour_key, "ticker")
            if disk_path.exists():
                log.error(
                    "BOARD FREEZE refuse rebake hour=%s — disk exists (%s) but restore failed",
                    hour_key,
                    disk_path.name,
                )
                out = dict(live)
                out["rank_pending_1h"] = False
                out["freeze_kind"] = ""
                out["rank_meta"] = {
                    **dict(live.get("rank_meta") or {}),
                    "hour_key": hour_key,
                    "provisional": False,
                    "freeze_restore_failed": True,
                }
                return out
            self._rank_freeze_key = hour_key
            freeze_px = _freeze_px_snapshot(live, kind="ticker")
            self._rank_freeze = {
                "rets": live_rets,
                "vols": dict(live.get("vols") or {}),
                "px": freeze_px,
                "kind": "ticker",
            }
            try:
                _save_entry_freeze_disk(
                    hour_key,
                    kind="ticker",
                    rets=dict(live_rets),
                    vols=dict(live.get("vols") or {}),
                    px=freeze_px,
                )
            except Exception:
                pass
            # Preview mirror only needed in 1H-rank mode (already branched above).
            log.info(
                "BOARD FREEZE hour=%s n_rets=%d kind=ticker source=%s n_scan=%s",
                hour_key,
                len(live_rets),
                live.get("source"),
                live.get("n_scan"),
            )
            fr = self._rank_freeze
            out = dict(live)
            out["rets"] = dict(fr.get("rets") or {})
            out["vols"] = dict(fr.get("vols") or {})
            out["px"] = self._remember_px(dict(live.get("px") or {}))
            out["source"] = "frozen_hour_rank+live_px"
            out["live_source"] = live.get("source")
            out["rank_pending_1h"] = False
            out["freeze_kind"] = "ticker"
            out["rank_meta"] = {
                **dict(live.get("rank_meta") or {}),
                "hour_key": hour_key,
                "provisional": False,
            }
            return out

        if not live_rets:
            log.warning(
                "BOARD FREEZE skip empty/stale snap hour=%s source=%s",
                hour_key,
                live.get("source"),
            )
        out = dict(live)
        if use_1h_rank:
            out["rets"] = {}
            out["vols"] = {}
        out["rank_pending_1h"] = bool(use_1h_rank)
        out["freeze_kind"] = "pending_1h" if use_1h_rank else ""
        out["rank_meta"] = {
            **dict(live.get("rank_meta") or {}),
            "hour_key": hour_key,
            "provisional": False,
            "pending_1h": bool(use_1h_rank),
        }
        return out

    def install_freeze_memory(
        self,
        hour_key: str,
        *,
        kind: str,
        rets: dict[str, float],
        vols: dict[str, float],
        px: dict[str, float] | None = None,
    ) -> bool:
        """Install freeze from an in-memory shared board (no disk round-trip)."""
        k = str(kind or "")
        want = self._want_freeze_kind()
        if k == "ticker" and want == "1h":
            return False
        if k == "1h" and want != "1h":
            return False
        if k and k not in ("1h", "ticker"):
            return False
        rets_d = {
            str(a): float(b) for a, b in dict(rets or {}).items()
        }
        if not _entry_freeze_usable({"rets": rets_d, "kind": k or want}, kind=k or want):
            return False
        if (
            self._rank_freeze_key == str(hour_key)
            and isinstance(self._rank_freeze, dict)
            and _entry_freeze_usable(self._rank_freeze, kind=k or want)
        ):
            return True
        self._rank_freeze_key = str(hour_key)
        self._rank_freeze = {
            "rets": rets_d,
            "vols": {str(a): float(b) for a, b in dict(vols or {}).items()},
            "px": {
                str(a): float(b)
                for a, b in dict(px or {}).items()
                if float(b or 0) > 0
            },
            "kind": k or want,
        }
        return True

    def apply_freeze_snapshot(
        self,
        hour_key: str,
        *,
        kind: str,
        rets: dict[str, float],
        vols: dict[str, float],
        px: dict[str, float] | None = None,
    ) -> None:
        """Install a shared freeze (startup warmup / multi-account sync).

        Write-once disk is source of truth for the hour: if cache exists, always
        install that — never replace with a mid-hour live rebake.
        """
        k = str(kind or "")
        want = self._want_freeze_kind()
        if k == "ticker" and want == "1h":
            # 1H entry mode: ignore ticker snaps (no provisional display / freeze).
            return
        if k == "1h" and want != "1h":
            log.warning(
                "apply_freeze skip kind=1h hour=%s (want %s)",
                hour_key,
                want,
            )
            return
        if k and k not in ("1h", "ticker"):
            log.warning("apply_freeze skip unknown kind=%s hour=%s", k, hour_key)
            return
        # Prefer write-once disk over any incoming live snap for this hour.
        disk = _load_entry_freeze_disk(str(hour_key), want)
        if disk is not None and _entry_freeze_usable(disk, kind=want):
            rets = dict(disk.get("rets") or {})
            vols = dict(disk.get("vols") or {})
            px_d = {
                str(a): float(b)
                for a, b in dict(disk.get("px") or {}).items()
                if float(b or 0) > 0
            }
            k = str(disk.get("kind") or want)
            if (
                self._rank_freeze_key == str(hour_key)
                and isinstance(self._rank_freeze, dict)
                and _entry_freeze_usable(self._rank_freeze, kind=k or want)
            ):
                # Backfill freeze px if memory freeze lacked it.
                if px_d and not dict((self._rank_freeze or {}).get("px") or {}):
                    self._rank_freeze["px"] = px_d
                return
            self._rank_freeze_key = str(hour_key)
            self._rank_freeze = {
                "rets": rets,
                "vols": vols,
                "px": px_d,
                "kind": k or want,
            }
            log.info(
                "apply_freeze from disk hour=%s kind=%s n_rets=%d",
                hour_key,
                k or want,
                len(rets),
            )
            return
        # Same-hour sticky: do not replace an already-installed entry freeze.
        if (
            self._rank_freeze_key == str(hour_key)
            and isinstance(self._rank_freeze, dict)
            and _entry_freeze_usable(self._rank_freeze, kind=k or want)
        ):
            return
        px_in = {
            str(a): float(b)
            for a, b in dict(px or {}).items()
            if float(b or 0) > 0
        }
        self._rank_freeze_key = str(hour_key)
        self._rank_freeze = {
            "rets": dict(rets or {}),
            "vols": dict(vols or {}),
            "px": px_in,
            "kind": k or want,
        }
        hk_s = str(hour_key)
        kind_s = str(k or want)
        rets_d = dict(rets or {})
        vols_d = dict(vols or {})
        px_d = dict(px_in)
        if self._bj01_wave_pending():
            self._defer_after_order(
                lambda hk=hk_s, kind=kind_s, rets=rets_d, vols=vols_d: self._save_freeze_from_memory(
                    hk, kind=kind, rets=rets, vols=vols
                )
            )
        else:
            try:
                _save_entry_freeze_disk(
                    hk_s,
                    kind=kind_s,
                    rets=rets_d,
                    vols=vols_d,
                    px=px_d,
                )
            except Exception:
                pass

    def _preinstall_entry_freeze_from_rank(
        self, hour_ts: int, built: dict[str, Any]
    ) -> bool:
        """Write-once freeze for ``hour_ts`` from t59/stage rank (before :00).

        Does **not** replace the current hour's sticky ``_rank_freeze`` (mid-hour
        polls still need it). Stores next-hour memory + disk so :00 only restores
        sticky — no ``force_hour_freeze`` rebake.
        """
        if not bool(self.cfg.board_freeze_hour):
            return False
        if not bool(getattr(self.cfg, "board_rank_1h", False)):
            return False
        raw = (os.getenv("BOARD_FREEZE_PREINSTALL") or "1").strip().lower()
        if raw in {"0", "false", "no", "off"}:
            return False
        hour_ts = int(hour_ts)
        hour_key = _bj_hour_key_from_ts(hour_ts)
        rets = {
            str(k): float(v)
            for k, v in dict((built or {}).get("rets") or {}).items()
        }
        vols = {
            str(k): float(v)
            for k, v in dict((built or {}).get("vols") or {}).items()
        }
        px = {
            str(k): float(v)
            for k, v in dict((built or {}).get("px") or {}).items()
            if float(v or 0) > 0
        }
        if not _entry_freeze_usable({"rets": rets, "kind": "1h"}, kind="1h"):
            return False
        payload = {"rets": rets, "vols": vols, "px": px, "kind": "1h"}
        self._rank_freeze_next_key = str(hour_key)
        self._rank_freeze_next = payload
        wrote = False
        try:
            wrote = bool(
                _save_entry_freeze_disk(
                    hour_key, kind="1h", rets=rets, vols=vols, px=px
                )
            )
        except Exception as e:
            log.warning("BOARD FREEZE preinstall disk hour=%s: %s", hour_key, e)
        log.info(
            "BOARD FREEZE preinstall hour=%s n_rets=%d n_px=%d disk=%s",
            hour_key,
            len(rets),
            len(px),
            "write" if wrote else "keep",
        )
        return True

    def _try_restore_entry_freeze(self, hour_key: str) -> bool:
        """Restore same-hour entry freeze from disk (restart mid-hour 鈫?BT parity)."""
        if not hour_key:
            return False
        want = self._want_freeze_kind()
        if (
            self._rank_freeze_key == hour_key
            and isinstance(self._rank_freeze, dict)
            and _entry_freeze_usable(self._rank_freeze, kind=want)
        ):
            return True
        # t59 preinstall: promote next-hour slot when the clock has rolled.
        nxt = self._rank_freeze_next if isinstance(self._rank_freeze_next, dict) else None
        if (
            str(self._rank_freeze_next_key or "") == str(hour_key)
            and nxt is not None
            and _entry_freeze_usable(nxt, kind=want)
        ):
            self._rank_freeze_key = str(hour_key)
            self._rank_freeze = {
                "rets": dict(nxt.get("rets") or {}),
                "vols": dict(nxt.get("vols") or {}),
                "px": {
                    str(a): float(b)
                    for a, b in dict(nxt.get("px") or {}).items()
                    if float(b or 0) > 0
                },
                "kind": str(nxt.get("kind") or want),
            }
            self._rank_freeze_next_key = ""
            self._rank_freeze_next = None
            log.info(
                "BOARD FREEZE promote preinstall hour=%s kind=%s n_rets=%d",
                hour_key,
                self._rank_freeze.get("kind"),
                len(self._rank_freeze.get("rets") or {}),
            )
            return True

        hit = _load_entry_freeze_disk(hour_key, want)
        src = ""
        if hit is None:
            # Fallback: account hour_snap / latest.json (written every commit).
            paths: list[Path] = [
                account_runs_dir(self.cfg.account_id) / "hour_snaps" / f"{hour_key}.json",
                self._latest_path(),
            ]
            for path in paths:
                if not path.exists():
                    continue
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    bf = raw.get("board_freeze") if "board_freeze" in raw else raw
                    if not isinstance(bf, dict):
                        continue
                    if str(bf.get("hour_key") or "") != hour_key:
                        continue
                    if not _entry_freeze_usable(bf, kind=want):
                        continue
                    hit = {
                        "hour_key": hour_key,
                        "kind": str(bf.get("kind") or want),
                        "rets": {
                            str(k): float(v)
                            for k, v in dict(bf.get("rets") or {}).items()
                        },
                        "vols": {
                            str(k): float(v)
                            for k, v in dict(bf.get("vols") or {}).items()
                        },
                        "px": {
                            str(k): float(v)
                            for k, v in dict(bf.get("px") or {}).items()
                            if float(v or 0) > 0
                        },
                    }
                    src = f"fallback:{path.parent.name}/{path.name}"
                    break
                except Exception:
                    continue
        else:
            src = str(hit.get("source") or "disk")

        if hit is None:
            return False
        kind = str(hit.get("kind") or want)
        if kind != want:
            return False
        self.apply_freeze_snapshot(
            hour_key,
            kind=kind,
            rets=dict(hit.get("rets") or {}),
            vols=dict(hit.get("vols") or {}),
            px=dict(hit.get("px") or {}),
        )
        # Persist into write-once cache if we only had hour_snap/latest.
        try:
            _save_entry_freeze_disk(
                hour_key,
                kind=kind,
                rets=dict(hit.get("rets") or {}),
                vols=dict(hit.get("vols") or {}),
                px=dict(hit.get("px") or {}),
            )
        except Exception:
            pass
        log.info(
            "BOARD FREEZE restore hour=%s kind=%s n_rets=%d src=%s",
            hour_key,
            kind,
            len(hit.get("rets") or {}),
            src or "disk",
        )
        return True

    def warmup_entry_freeze(
        self,
        *,
        timeout_sec: float | None = None,
        stop_flag: Optional[Callable[[], bool]] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
        arm: bool = False,
    ) -> dict[str, Any]:
        """Wait until current-hour freeze is ready.

        Does **not** arm entries unless ``arm=True`` (callers should sync freeze to
        all accounts first, then set ``_entries_armed``).

        With board_rank_1h: build 1H in bg, ticker preview for chart only,
        then install 1H as the only entry freeze. Timeout without 1H 鈫?not ready
        (never arm entries on ticker).
        """
        if not bool(self.cfg.board_freeze_hour):
            if arm:
                self._entries_armed = True
            return {"ok": True, "kind": "nofreeze"}

        raw_to = (os.getenv("BOARD_FREEZE_WARMUP_SEC") or "").strip()
        if timeout_sec is None:
            try:
                timeout_sec = float(raw_to) if raw_to else 900.0
            except Exception:
                timeout_sec = 900.0
        timeout_sec = max(30.0, float(timeout_sec))

        t0 = time.time()
        hour_key, hour_ts = _bj_hour_open_ms()

        use_1h = bool(getattr(self.cfg, "board_rank_1h", False))
        if use_1h:
            try:
                self.ensure_next_hour_board_stage()
            except Exception as e:
                log.warning("warmup hour stage: %s", e)
        # EXE / code restart mid-hour: reuse sticky freeze 鈥?never rebake from live.
        if self._try_restore_entry_freeze(hour_key):
            n_rets = len((self._rank_freeze or {}).get("rets") or {})
            kind = str((self._rank_freeze or {}).get("kind") or "")
            ok = (
                self._rank_freeze_key == hour_key
                and kind == self._want_freeze_kind()
                and n_rets >= 8
            )
            if arm and ok:
                self._entries_armed = True
            if ok and not use_1h:
                return {
                    "ok": True,
                    "kind": kind,
                    "hour_key": hour_key,
                    "n_rets": n_rets,
                    "sec": round(time.time() - t0, 1),
                    "restored": True,
                    "reason": None,
                }
            # 1H mode: restored entry freeze is enough to arm; still kick prev for displace.
            if ok and use_1h and kind == "1h":
                self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                if arm:
                    self._entries_armed = True
                return {
                    "ok": True,
                    "kind": "1h",
                    "hour_key": hour_key,
                    "n_rets": n_rets,
                    "sec": round(time.time() - t0, 1),
                    "restored": True,
                    "reason": None,
                }

        # EXE restart: reuse same-hour 1H disk cache only when entry freeze is 1H.
        if use_1h:
            restored = _hydrate_1h_cache(hour_key)
            if restored is not None and _1h_rank_usable(restored):
                log.info(
                    "BOARD warmup hydrate 1H hour=%s n_ok=%s",
                    hour_key,
                    restored.get("n_ok"),
                )

        def _freeze_ticker() -> None:
            """Ticker-mode only: install hour-open ticker freeze. Skip in 1H mode."""
            if use_1h:
                return
            try:
                # Never overwrite a restored / already-installed same-hour freeze.
                if self._entry_freeze_ready(hour_key):
                    return
                ticker = dict(self._snap_board_fast())
                ticker["source"] = ticker.get("source") or "tickers_open24_full"
                ticker["rank_pending_1h"] = False
                self._entry_board(ticker)
            except Exception as e:
                log.warning("warmup ticker freeze failed: %s", e)

        _freeze_ticker()

        if not use_1h:
            n_rets = len((self._rank_freeze or {}).get("rets") or {})
            kind = str((self._rank_freeze or {}).get("kind") or "")
            ok = (
                self._rank_freeze_key == hour_key
                and kind == "ticker"
                and n_rets >= 8
            )
            if arm and ok:
                self._entries_armed = True
            return {
                "ok": ok,
                "kind": "ticker" if ok else kind or "ticker",
                "hour_key": hour_key,
                "n_rets": n_rets,
                "sec": round(time.time() - t0, 1),
                "reason": None if ok else "ticker_freeze_empty",
            }

        self._rank_open_nh_1h_ensure_bg(hour_ts)
        self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
        if on_progress:
            on_progress(0.0, "building_1h")

        while True:
            if stop_flag and stop_flag():
                return {"ok": False, "reason": "stopped", "sec": round(time.time() - t0, 1)}

            # Hour may roll during long warmup 鈥?never stamp old rets on new key.
            cur_key, cur_ts = _bj_hour_open_ms()
            if cur_key != hour_key:
                log.warning(
                    "BOARD warmup hour rolled %s 鈫?%s; rebuild",
                    hour_key,
                    cur_key,
                )
                hour_key, hour_ts = cur_key, cur_ts
                self._rank_freeze_key = ""
                self._rank_freeze = None
                self._rank_freeze_ticker = None
                _freeze_ticker()
                self._rank_open_nh_1h_ensure_bg(hour_ts)
                self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)

            rank = self._rank_open_nh_1h_peek(hour_ts)
            prev = self._rank_open_nh_1h_peek(int(hour_ts) - HOUR_MS)
            if rank is not None and _1h_rank_usable(rank):
                # Prefer having prev for displace; keep waiting until timeout.
                prev_ok = prev is not None and _1h_rank_usable(prev)
                elapsed = time.time() - t0
                if not prev_ok and elapsed < timeout_sec:
                    self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
                    if on_progress:
                        on_progress(elapsed, "building_prev_1h")
                    time.sleep(2.0)
                    continue
                board = {
                    "rets": dict(rank.get("rets") or {}),
                    "vols": dict(rank.get("vols") or {}),
                    "px": self._snap_px_tickers(),
                    "open_px": {
                        str(k): float(v)
                        for k, v in dict(rank.get("px") or {}).items()
                        if float(v or 0) > 0
                    },
                    "source": "1h_open_nh+live_px",
                    "rank_pending_1h": False,
                }
                self._entry_board(board)
                if arm:
                    self._entries_armed = True
                sec = round(time.time() - t0, 1)
                log.info(
                    "BOARD warmup ready kind=1h hour=%s n=%s prev_ok=%s sec=%s",
                    hour_key,
                    len(board["rets"]),
                    prev_ok,
                    sec,
                )
                if on_progress:
                    on_progress(sec, "ready_1h")
                return {
                    "ok": True,
                    "kind": "1h",
                    "hour_key": self._rank_freeze_key or hour_key,
                    "n_rets": len(board["rets"]),
                    "prev_ok": prev_ok,
                    "sec": sec,
                }
            elapsed = time.time() - t0
            if elapsed >= timeout_sec:
                # Never arm / open on ticker 鈥?fail closed until 1H exists.
                log.error(
                    "BOARD warmup timeout %.0fs 鈥?no 1H freeze (ticker not used for entries)",
                    timeout_sec,
                )
                if on_progress:
                    on_progress(elapsed, "timeout_no_1h")
                return {
                    "ok": False,
                    "reason": "timeout_no_1h_freeze",
                    "kind": "pending_1h",
                    "timeout": True,
                    "hour_key": hour_key,
                    "n_rets": len((self._rank_freeze or {}).get("rets") or {}),
                    "sec": round(elapsed, 1),
                }
            if on_progress:
                on_progress(elapsed, "building_1h")
            time.sleep(2.0)

    def _board_snap_meta(
        self, board: dict[str, Any], *, long_board: bool = False
    ) -> dict[str, Any]:
        rets = {str(k): float(v) for k, v in (board.get("rets") or {}).items()}
        top = raw_board_top_n(
            rets, top_n=max(1, int(self.cfg.top_n)), long_board=long_board
        )
        return {"top": top, "rets": rets, "long_board": bool(long_board)}

    def _prepare_displace(
        self, board: dict[str, Any], *, long_board: bool = False
    ) -> tuple[list[str], dict[str, float], bool, dict[str, Any]]:
        """Return (prev_top, prev_rets, record_snap, snap).

        BT parity (v0.5.67): every pick 鈥?including mid-hour refill 鈥?compares
        current TopN vs **previous BJ hour** board (not hour-open anchor).
        """
        hour_key, hour_ts = _bj_hour_open_ms()
        snap = self._board_snap_meta(board, long_board=long_board)
        if self._board_hour_key and self._board_hour_key != hour_key:
            # Prefer cached 1H for the hour that just ended.
            # Never lock ticker hour_final as prev when 1H-rank is on (poisons displace).
            peeked_prev = None
            if bool(getattr(self.cfg, "board_rank_1h", False)):
                peeked_prev = self._rank_open_nh_1h_peek(int(hour_ts) - HOUR_MS)
            if peeked_prev and _1h_rank_usable(peeked_prev):
                self._board_prev_hour = self._board_snap_meta(
                    {
                        "rets": dict(peeked_prev.get("rets") or {}),
                        "vols": dict(peeked_prev.get("vols") or {}),
                    },
                    long_board=False,
                )
                self._board_prev_hour["kind"] = "1h"
            elif not bool(getattr(self.cfg, "board_rank_1h", False)):
                # Ticker freeze mode: previous hour = last snap of the hour that ended.
                if self._board_hour_final and (self._board_hour_final or {}).get("rets"):
                    self._board_prev_hour = dict(self._board_hour_final)
                    self._board_prev_hour["kind"] = "ticker"
                elif self._board_prev_hour and str(
                    (self._board_prev_hour or {}).get("kind") or ""
                ) == "ticker":
                    pass  # already stashed from _entry_board hour-roll
                else:
                    self._board_prev_hour = None
            else:
                self._board_prev_hour = None
                if bool(getattr(self.cfg, "board_rank_1h", False)):
                    self._rank_open_nh_1h_ensure_bg(int(hour_ts) - HOUR_MS)
            self._board_hour_anchor = None
            self._board_hour_final = None
            self._displace_block_since.clear()
        self._board_hour_key = hour_key

        # Fill / upgrade prev for displace.
        # Ticker mode: ALWAYS prefer prior-hour *open* ticker freeze on disk
        # over hour_final / 1h_proxy. hour_final is end-of-hour live snap and
        # will mis-label 假上榜 on chart (and can diverge from live entry if
        # disk warmup won the race). kind=ticker from hour_final must not block
        # the disk upgrade.
        want_1h_prev = bool(getattr(self.cfg, "board_rank_1h", False))
        kind_now = str((self._board_prev_hour or {}).get("kind") or "")
        src_now = str((self._board_prev_hour or {}).get("source") or "")
        disk_src = src_now.startswith("disk:") or "disk_freeze" in src_now
        need_prev = not self._board_prev_hour or (
            want_1h_prev and kind_now != "1h"
        ) or (not want_1h_prev and (kind_now != "ticker" or not disk_src))
        if need_prev:
            meta: dict[str, Any] = {}
            if not want_1h_prev:
                prev_key = _bj_hour_key_from_ts(int(hour_ts) - HOUR_MS)
                hit = _load_entry_freeze_disk(prev_key, "ticker")
                if hit and hit.get("rets"):
                    meta = self._board_snap_meta(
                        {
                            "rets": dict(hit.get("rets") or {}),
                            "vols": dict(hit.get("vols") or {}),
                        },
                        long_board=False,
                    )
                    meta["kind"] = "ticker"
                    meta["source"] = str(
                        hit.get("source") or f"disk:{prev_key}_ticker"
                    )
            if not meta.get("rets"):
                meta = self._prev_hour_board_meta(hour_ts, long_board=False)
                if meta.get("rets"):
                    meta["kind"] = "1h" if want_1h_prev else "1h_proxy"
            if meta.get("rets"):
                self._board_prev_hour = meta

        prev = self._board_prev_hour or {}
        prev_rets = dict(prev.get("rets") or {})
        # Recompute TopN for the requested side from stored rets.
        prev_top = raw_board_top_n(
            prev_rets,
            top_n=max(1, int(self.cfg.top_n)),
            long_board=long_board,
        )
        return (
            prev_top,
            prev_rets,
            True,
            snap,
        )

    def _prev_hour_board_meta(
        self, hour_ts: int, *, long_board: bool = False
    ) -> dict[str, Any]:
        """Causal previous-hour TopN meta for displace (BT raw_top_n(hour-1H)).

        Used for both 1H-rank and ticker entry-freeze (ticker cold-start has no
        prior ticker stash). Non-blocking by default: if prev 1H not cached yet,
        kick bg and return {}. Displace then pass-through until prev arrives.
        """
        prev_ts = int(hour_ts) - HOUR_MS
        try:
            built = self._rank_open_nh_1h_peek(prev_ts)
            if built is None:
                if _board_1h_block_wait():
                    got = self._rank_open_nh_1h_at(prev_ts)
                    built = got if _1h_rank_usable(got) else None
                else:
                    self._rank_open_nh_1h_ensure_bg(prev_ts)
                    return {}
            if not built or not _1h_rank_usable(built):
                self._rank_open_nh_1h_ensure_bg(prev_ts)
                return {}
            return self._board_snap_meta(
                {
                    "rets": dict(built.get("rets") or {}),
                    "vols": dict(built.get("vols") or {}),
                },
                long_board=long_board,
            )
        except Exception as e:
            log.warning("prev-hour 1H board for displace failed: %s", e)
            return {}

    def _eff_max_abs(self) -> float:
        try:
            x = float(self.cfg.max_abs_ret)
        except Exception:
            x = 0.30
        if x <= 0.0 or x >= 10.0:
            return 1e9
        return x

    def _prior_2h_trend_ok(self, inst: str, hour_ts: int, side: str) -> bool:
        """Causal: last 2 completed 1H closes descending (short) / ascending (long).

        Matches BT ``prior_2h_trend_ok``: need closes at h-1, h-2, h-3.
        """
        try:
            rows = self._load_1h_rows_tip(str(inst), need_ts=int(hour_ts), allow_tip=False)
        except Exception:
            return False
        by_ts: dict[int, list[str]] = {}
        for r in rows or []:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        closes: list[float] = []
        for k in (1, 2, 3):
            row = by_ts.get(int(hour_ts) - k * HOUR_MS)
            if not row:
                return False
            try:
                c = float(row[4])
            except Exception:
                return False
            if c <= 0:
                return False
            closes.append(c)
        if str(side).lower() == "long":
            return closes[0] > closes[1] > closes[2]
        return closes[0] < closes[1] < closes[2]

    def _prior_1h_vs_side(self, inst: str, hour_ts: int, side: str) -> str | None:
        """Prior completed 1H open→close vs entry side: with|against|None.

        Matches BT ``prior_1h_vs_side``.
        """
        try:
            rows = self._load_1h_rows_tip(str(inst), need_ts=int(hour_ts), allow_tip=False)
        except Exception:
            return None
        by_ts: dict[int, list[str]] = {}
        for r in rows or []:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        row = by_ts.get(int(hour_ts) - HOUR_MS)
        if not row:
            return None
        try:
            o = float(row[1])
            c = float(row[4])
        except Exception:
            return None
        if o <= 0 or c <= 0:
            return None
        ch = c / o - 1.0
        if abs(ch) < 1e-12:
            return None
        want_up = str(side).lower() == "long"
        if want_up:
            return "with" if ch > 0 else "against"
        return "with" if ch < 0 else "against"

    def _prior_1h_ch(self, inst: str, hour_ts: int) -> float | None:
        """Prior completed 1H open→close. Matches BT skip_prior1h_ext."""
        try:
            rows = self._load_1h_rows_tip(str(inst), need_ts=int(hour_ts), allow_tip=False)
        except Exception:
            return None
        by_ts: dict[int, list[str]] = {}
        for r in rows or []:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        row = by_ts.get(int(hour_ts) - HOUR_MS)
        if not row:
            return None
        try:
            o = float(row[1])
            c = float(row[4])
        except Exception:
            return None
        if o <= 0 or c <= 0:
            return None
        return c / o - 1.0

    def _skip_prior1h_ext(self, inst: str, hour_ts: int, side: str) -> bool:
        thr = max(0.0, float(getattr(self.cfg, "entry_skip_prior1h_ext", 0) or 0))
        if thr <= 0:
            return False
        if bool(getattr(self.cfg, "entry_skip_prior1h_ext_short_only", False)) and str(
            side
        ).lower() != "short":
            return False
        ch = self._prior_1h_ch(str(inst), int(hour_ts))
        if ch is None:
            return False
        if str(side).lower() == "long":
            return float(ch) > thr + 1e-15
        return float(ch) < -thr - 1e-15

    def _long_short_h_top(self, hour_ts: int, rh: int, top_n: int) -> set[str]:
        """Top-N gainers on open/open-rh board (BT long_short_h_top)."""
        try:
            b = self._rank_open_nh_1h_at(int(hour_ts), rank_h=max(1, int(rh)))
        except Exception:
            return set()
        if not isinstance(b, dict):
            return set()
        rets = b.get("rets") or {}
        vols = b.get("vols") or {}
        min_vol = float(self.cfg.min_vol or 0)
        out: list[str] = []
        for inst, rr in sorted(rets.items(), key=lambda x: x[1], reverse=True):
            if float(rr) <= 0:
                continue
            if float(vols.get(inst) or 0) < min_vol:
                continue
            out.append(str(inst))
            if len(out) >= max(1, int(top_n)):
                break
        return set(out)

    def _adverse_move_6h(self, inst: str, hour_ts: int, *, side: str) -> float | None:
        """6H extreme → open adverse move.

        long: (high_6h − open)/high — 高点回撤
        short: (open − low_6h)/low — 低点反弹
        """
        hts = int(hour_ts)
        try:
            rows = self._load_1h_rows_tip(
                inst, need_ts=hts - HOUR_MS, allow_tip=False
            )
        except Exception:
            rows = []
        by_ts: dict[int, list[str]] = {}
        for r in rows or []:
            try:
                by_ts[int(float(r[0]))] = r
            except Exception:
                continue
        tl = None
        if int(getattr(self, "_thin_open_hour", 0) or 0) == hts:
            try:
                tl = float((self._thin_open_px or {}).get(inst) or 0) or None
            except Exception:
                tl = None
        if tl is None:
            try:
                tl = float((self._px_last or {}).get(inst) or 0) or None
            except Exception:
                tl = None
        o, _src = _hour_open_from_1h(by_ts, hts, ticker_last=tl)
        if o is None or o <= 0:
            return None
        hi = None
        lo = None
        for k in range(1, 7):
            r = by_ts.get(int(hour_ts) - k * HOUR_MS)
            if not r:
                continue
            try:
                h = float(r[2])
                l = float(r[3])
            except Exception:
                continue
            if h > 0:
                hi = h if hi is None else max(hi, h)
            if l > 0:
                lo = l if lo is None else min(lo, l)
        if str(side).lower() == "long":
            if hi is None or hi <= 0:
                return None
            return (hi - o) / hi
        if lo is None or lo <= 0:
            return None
        return (o - lo) / lo

    def _pick_board(
        self,
        board: dict[str, Any],
        *,
        long_board: bool = False,
        entry_side: str | None = None,
        max_picks: int | None = None,
        walk_down: bool | None = None,
    ) -> list[tuple[str, float, float]]:
        board_g = self._board_level_gates(board, long_board=long_board)
        if not board_g["ok"]:
            return []
        rets = board["rets"]
        vols = board["vols"]
        px = board["px"]
        side = str(entry_side or ("long" if long_board else "short")).lower()
        if side not in {"long", "short"}:
            side = "long" if long_board else "short"
        prior_2h_on = bool(getattr(self.cfg, "entry_prior_2h_trend", False))
        skip_prior1h_against = bool(
            getattr(self.cfg, "skip_short_prior1h_against", False)
        )
        long_req_rh = max(0, int(getattr(self.cfg, "long_require_rank_h", 0) or 0))
        long_req_top = max(1, int(getattr(self.cfg, "long_require_top_n", 5) or 5))
        skip_prior1h_ext_thr = max(
            0.0, float(getattr(self.cfg, "entry_skip_prior1h_ext", 0) or 0)
        )
        hour_ts_pick = 0
        if (
            prior_2h_on
            or skip_prior1h_against
            or long_req_rh > 0
            or skip_prior1h_ext_thr > 0
        ):
            try:
                hour_ts_pick = int((int(board.get("hour_ts") or 0) // HOUR_MS) * HOUR_MS)
            except Exception:
                hour_ts_pick = 0
            if hour_ts_pick <= 0:
                hour_ts_pick = int(time.time() * 1000) // HOUR_MS * HOUR_MS
        long_sh_top: set[str] | None = None
        if side == "long" and long_req_rh > 0 and hour_ts_pick > 0:
            long_sh_top = self._long_short_h_top(hour_ts_pick, long_req_rh, long_req_top)
        if long_board:
            ranked = sorted(rets.items(), key=lambda x: x[1], reverse=True)
        else:
            ranked = sorted(rets.items(), key=lambda x: x[1])
        top_n = max(1, int(self.cfg.top_n))
        need = max(1, int(max_picks if max_picks is not None else top_n))
        do_walk = (
            bool(self.cfg.walk_down_fill) if walk_down is None else bool(walk_down)
        )
        deny = self._deny_set()
        max_abs = self._eff_max_abs()
        skip_dd6 = max(0.0, float(getattr(self.cfg, "skip_dd_6h", 0.0) or 0.0))
        _dd6_l = getattr(self.cfg, "skip_dd_6h_long", None)
        skip_dd6_long = (
            skip_dd6 if _dd6_l is None else max(0.0, float(_dd6_l))
        )
        now_ms = int(time.time() * 1000)
        min_age_on = float(self.cfg.min_list_age_days or 0) > 0
        if min_age_on:
            # 开仓选币前强制拉 instruments，避免新币 listTime 未进缓存被放行
            self._ensure_list_times_before_entry(force=True)
        # Sequential TopN pool (deny / young listing / |r|>=max do not occupy slots).
        # Displace gates use this pool so gated names still see displace.
        pool_top: list[str] = []
        for inst, rr in ranked:
            if inst in deny:
                continue
            if min_age_on and self._inst_too_young(str(inst), now_ms):
                continue
            try:
                if abs(float(rr)) >= max_abs:
                    continue
            except Exception:
                continue
            pool_top.append(str(inst))
            if len(pool_top) >= top_n:
                break
        displace_on = bool(self.cfg.board_displace_filter)
        prev_top: list[str] = []
        prev_rets: dict[str, float] = {}
        freeze_anchor = False
        snap: dict[str, Any] = {}
        now_top: list[str] = list(pool_top)
        now_rets: dict[str, float] = {}
        if displace_on:
            prev_top, prev_rets, freeze_anchor, snap = self._prepare_displace(
                board, long_board=long_board
            )
            # 鐜颁环/鏀剁泭鐢ㄥ叏甯傚満锛汿op 鎴愬憳鐢ㄩ『寤舵睜锛堥棬鎺у椤轰綅甯佸悓鏍风敓鏁堬級
            now_rets = dict(rets)
            # 涓婁竴灏忔椂 Top 鍚屾牱鎸?deny/鏂板竵/|r|鈮ax 椤哄欢锛屼笌 BT pool_top_n 瀵归綈
            if prev_rets:
                if long_board:
                    prev_ranked = sorted(prev_rets.items(), key=lambda x: x[1], reverse=True)
                else:
                    prev_ranked = sorted(prev_rets.items(), key=lambda x: x[1])
                prev_pool: list[str] = []
                for pinst, prr in prev_ranked:
                    if str(pinst) in deny:
                        continue
                    if min_age_on and self._inst_too_young(str(pinst), now_ms):
                        continue
                    try:
                        if abs(float(prr)) >= max_abs:
                            continue
                    except Exception:
                        continue
                    prev_pool.append(str(pinst))
                    if len(prev_pool) >= top_n:
                        break
                prev_top = prev_pool
            if not prev_rets:
                log.info(
                    "displace deferred (prev hour pending) long=%s freeze=%s",
                    long_board,
                    (self._rank_freeze or {}).get("kind"),
                )
        picked: list[tuple[str, float, float]] = []
        considered = 0
        for inst, rr in ranked:
            if len(picked) >= need:
                break
            if self._inst_entry_blocked(inst):
                why = (
                    "sl_inst_cool"
                    if self._inst_in_sl_cool(inst)
                    else "trail_cool"
                    if self._inst_in_trail_cool(inst)
                    else "entry_blocked"
                )
                log.info("skip %s %s", inst, why)
                continue
            last_px = 0.0
            try:
                last_px = float((px or {}).get(inst) or 0)
            except Exception:
                last_px = 0.0
            if last_px <= 0:
                try:
                    last_px = float(self._px_last.get(inst) or 0)
                except Exception:
                    last_px = 0.0
            if last_px > 0 and self._tp_pullback_blocks(inst, last_px):
                log.info(
                    "skip %s tp_pullback last=%s need=%.2f%%",
                    inst,
                    last_px,
                    float(self.cfg.tp_pullback_pct or 0) * 100.0,
                )
                continue
            # deny / young listing / |r|>=max_abs: do not occupy TopN slots (顺延).
            if inst in deny:
                log.info("skip %s deny_skip (顺延)", inst)
                continue
            if min_age_on and self._inst_too_young(str(inst), now_ms):
                log.info(
                    "skip %s min_list_age (顺延) need=%.0fd",
                    inst,
                    float(self.cfg.min_list_age_days or 0),
                )
                continue
            try:
                ar = abs(float(rr))
            except Exception:
                continue
            if ar >= max_abs:
                log.info(
                    "skip %s abs>=max (顺延) ar=%.3f max=%.3f",
                    inst,
                    ar,
                    max_abs,
                )
                continue
            if prior_2h_on and not self._prior_2h_trend_ok(
                str(inst), int(hour_ts_pick), side
            ):
                log.info(
                    "skip %s prior_2h_trend side=%s (顺延)",
                    inst,
                    side,
                )
                continue
            if (
                side == "short"
                and skip_prior1h_against
                and hour_ts_pick > 0
                and self._prior_1h_vs_side(str(inst), int(hour_ts_pick), side)
                == "against"
            ):
                log.info("skip %s prior1h_against side=short (顺延)", inst)
                continue
            if long_sh_top is not None and str(inst) not in long_sh_top:
                log.info(
                    "skip %s long_short_h_top rh=%s top=%s (顺延)",
                    inst,
                    long_req_rh,
                    long_req_top,
                )
                continue
            if self._entry_btc_lag_skip(str(inst), side):
                continue
            if hour_ts_pick > 0 and self._skip_prior1h_ext(
                str(inst), int(hour_ts_pick), side
            ):
                log.info(
                    "skip %s prior1h_ext side=%s (顺延)",
                    inst,
                    side,
                )
                continue
            if not do_walk:
                considered += 1
                if considered > top_n:
                    break
            # After slotting into TopN pool, still require full gates to open.
            if ar < self.cfg.min_abs_ret:
                continue
            # Short = loser board only; long = winner board only. Walk-down must not
            # spill into the opposite side (e.g. short TSLA because |r|>=5%).
            if long_board:
                if float(rr) <= 0:
                    continue
            elif float(rr) >= 0:
                continue
            if vols.get(inst, 0) < self.cfg.min_vol:
                continue
            if last_px <= 0:
                continue
            if skip_dd6 > 0 or skip_dd6_long > 0:
                try:
                    hour_ts = int(
                        (int(board.get("hour_ts") or 0) // HOUR_MS) * HOUR_MS
                    )
                    if hour_ts <= 0:
                        hour_ts = int(time.time() * 1000) // HOUR_MS * HOUR_MS
                    side = "long" if long_board else "short"
                    dd6_thr = skip_dd6_long if side == "long" else skip_dd6
                    if dd6_thr > 0:
                        adv = self._adverse_move_6h(str(inst), hour_ts, side=side)
                        if adv is not None and float(adv) >= dd6_thr - 1e-15:
                            log.info(
                                "skip %s adverse6h(%s)=%.3f >= %.3f",
                                inst,
                                side,
                                float(adv),
                                dd6_thr,
                            )
                            continue
                except Exception:
                    pass
            if displace_on and prev_rets and not passes_board_displace(
                inst,
                now_top=now_top,
                now_rets=now_rets,
                prev_top=prev_top,
                prev_rets=prev_rets,
                long_board=long_board,
            ):
                # BT parity: hard skip vs prev hour (no block_sec aging allow)
                log.info("skip %s fake_board_displace (vs prev hour)", inst)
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
            picked.append((inst, last_px, rr))
        if displace_on:
            if self._board_hour_anchor is None:
                self._board_hour_anchor = snap
            self._board_hour_final = snap
        return picked

    def _pick_shorts(
        self,
        board: dict[str, Any],
        *,
        max_picks: int | None = None,
        walk_down: bool | None = None,
    ) -> list[tuple[str, float, float]]:
        return self._pick_board(
            board, long_board=False, max_picks=max_picks, walk_down=walk_down
        )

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

    def _cap_order_sz(self, inst_id: str, sz: float) -> float:
        """Floor to lotSz. Do not round up to a whole contract or to minSz."""
        meta = self._inst_meta(inst_id)
        min_sz = float(meta.get("minSz") or 1)
        lot_sz = float(meta.get("lotSz") or min_sz or 1)
        if lot_sz <= 0:
            lot_sz = min_sz if min_sz > 0 else 1.0
        out = float(sz)
        cap = self._max_order_sz(inst_id)
        if cap is not None and cap > 0:
            out = min(out, float(cap))
        steps = math.floor((out + 1e-9) / lot_sz)
        out = steps * lot_sz
        if out + 1e-9 < min_sz:
            return 0.0
        return round(out, 8)

    def _fmt_sz(self, inst_id: str, sz: float) -> str:
        meta = self._inst_meta(inst_id)
        lot = float(meta.get("lotSz") or meta.get("minSz") or 1)
        if lot >= 1:
            return str(int(math.floor(float(sz) + 1e-9)))
        text = f"{lot:.12f}".rstrip("0")
        dec = len(text.partition(".")[2]) if "." in text else 0
        return f"{float(sz):.{max(dec, 0)}f}"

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

    def _leg_margin_usdt(self, leg: dict[str, Any]) -> float:
        """BT-style booked margin ≈ notional / lever from local leg."""
        try:
            entry = float(leg.get("entry") or 0.0)
            sz = float(leg.get("sz") or 0.0)
        except Exception:
            return 0.0
        if entry <= 0 or sz <= 0:
            return 0.0
        # Prefer stored margin when present (seeded / future legs).
        for key in ("margin", "imr", "margin_usdt"):
            raw = leg.get(key)
            if raw not in (None, "", 0, "0"):
                try:
                    m = float(raw)
                    if m > 0:
                        return m
                except Exception:
                    pass
        inst = str(leg.get("inst_id") or "")
        ct = 1.0
        if inst:
            try:
                ct = float((self._inst_meta(inst) or {}).get("ctVal") or 1.0) or 1.0
            except Exception:
                ct = 1.0
        lev = max(float(self.cfg.lever or 1.0), 1e-9)
        return (sz * entry * ct) / lev

    def _locked_margin(self) -> float:
        """Sum of open-leg booked margins (BT ``sum(L.margin)``)."""
        return float(
            sum(self._leg_margin_usdt(x) for x in list(self.state.open_legs or []))
        )

    def _risk_sleeve_equity(self, total_eq: float) -> float:
        """Sizing equity under risk_sleeve_frac (BT parity).

        trade = seed + frac×(total−seed) when total>seed; else total.
        Real exchange balance is unchanged — only the sizing base shrinks.
        """
        te = max(0.0, float(total_eq or 0.0))
        frac = max(0.0, min(1.0, float(getattr(self.cfg, "risk_sleeve_frac", 0) or 0)))
        if frac <= 0:
            return te
        seed = float(getattr(self.cfg, "risk_sleeve_seed", 0) or 0)
        if seed <= 0:
            seed = float(self.cfg.seed_equity or 500.0)
        if te <= seed:
            return te
        return float(seed) + frac * (te - float(seed))

    def _bt_free_equity(self, equity: float | None = None) -> float:
        """BT free = mtm − locked. ``equity`` should be totalEq (≈ BT mtm_eq).

        When risk_sleeve_frac>0, free is computed on the sleeve equity.
        """
        eq = float(equity) if equity is not None and equity > 0 else 0.0
        if eq <= 0:
            eq = float(getattr(self, "_last_equity", 0.0) or 0.0)
        if eq <= 0:
            eq = float(self.cfg.seed_equity or 0.0)
        eq = self._risk_sleeve_equity(eq)
        return max(0.0, eq - self._locked_margin())

    def _margin_budget(
        self,
        equity: float | None = None,
        *,
        avail: float | None = None,
        now: Optional[datetime] = None,
        n_pending: int = 1,
        bj01_wave: bool = False,
    ) -> float:
        """Per-leg margin for this open batch — aligned to BT ``try_enter`` / bj01.

        - Anytime (non-bj01): ``slot = eq*0.95/N``; ``each = min(slot, free*0.90/n)``
        - bj01 wave (equal fallback): ``wave = free*0.95``; ``each = min(wave, free*0.90)/n``
          Prefer ``_bj01_margins_for_pending`` (side share + survivor re-split).
        - Exchange ``availEq`` only clamps the *batch* once; not a second equity source.
        - ``risk_sleeve_frac``: size off sleeve equity (seed+f×(total−seed)).
        """
        del now  # kept for call-site compat
        eq_total = float(equity) if equity is not None and equity > 0 else 0.0
        if eq_total <= 0:
            eq_total = float(getattr(self, "_last_equity", 0.0) or 0.0)
        if eq_total <= 0:
            eq_total = float(self.cfg.seed_equity or 0.0)
        eq = self._risk_sleeve_equity(eq_total)
        n = max(1, int(n_pending or 1))
        # free already sleeve-aware via _bt_free_equity; pass total so it
        # converts once (avoid double sleeve if caller pre-converted).
        free = max(0.0, eq - self._locked_margin())
        soft_mult = (
            float(self.cfg.daily_sl_soft_mult or 0.5) if self._soft_armed() else 1.0
        )
        cap = float(self.cfg.max_margin_usdt or 0.0)
        fixed_frac = max(0.0, float(getattr(self.cfg, "fixed_slot_frac", 0) or 0))
        if fixed_frac > 0:
            n_slots = max(1, int(self.cfg.max_slots or 8))
            budget = max(0.0, eq) * fixed_frac / float(n_slots) * soft_mult
            if cap > 0:
                budget = min(budget, cap)
            return max(0.0, budget)
        if bj01_wave:
            # BT equal-split fallback (no pick_jobs): wave=free×0.95 then min(…, free×0.90)/n
            wave = free * 0.95 * soft_mult
            budget = min(wave, free * 0.90) / float(n)
        else:
            n_win = self._windows_per_day()
            slot = (max(0.0, eq * 0.95) / float(n_win)) * soft_mult
            room = min(free * 0.90, slot * float(n))
            budget = min(slot, room / float(n)) if n > 0 else 0.0
        if cap > 0:
            budget = min(budget, cap)
        # Exchange safety: one snapshot clamp so mid-wave legs stay equal (BT-like).
        if not self.cfg.dry_run:
            if avail is None:
                av = self._avail_usdt()
            else:
                av = float(avail)
            if av > 0:
                exch_each = (av * 0.90) / float(n)
                if exch_each + 1e-9 < budget:
                    log.info(
                        "size plan: BT budget %.2f > availEq*0.90/n %.2f — clamp "
                        "(free=%.2f locked=%.2f eq=%.2f n=%s bj01=%s)",
                        budget,
                        exch_each,
                        free,
                        self._locked_margin(),
                        eq,
                        n,
                        bj01_wave,
                    )
                    budget = exch_each
        return max(0.0, budget)

    def _bj01_margins_for_pending(
        self,
        pending: list[tuple[str, float, float, str]],
        pick_jobs: list[tuple[str, int, list]],
        equity: float | None = None,
        *,
        avail: float | None = None,
    ) -> dict[str, float]:
        """BT bj01 sizing: wave=free×0.95; side_budget=wave×(side_plan/n_plan);
        each = min(side_budget, free×0.90) / n_survivors_on_side.

        ``pick_jobs`` = wave plan (post thin/div, like BT ``picks``).
        ``pending`` = local survivors (cool/lag/held), like BT ``candidates``.
        Same-side filtered legs redistribute to remaining; cross-side share stays.
        """
        eq_total = float(equity) if equity is not None and equity > 0 else 0.0
        if eq_total <= 0:
            eq_total = float(getattr(self, "_last_equity", 0.0) or 0.0)
        if eq_total <= 0:
            eq_total = float(self.cfg.seed_equity or 0.0)
        eq = self._risk_sleeve_equity(eq_total)
        free = max(0.0, eq - self._locked_margin())
        soft_mult = (
            float(self.cfg.daily_sl_soft_mult or 0.5) if self._soft_armed() else 1.0
        )
        cap = float(self.cfg.max_margin_usdt or 0.0)
        fixed_frac = max(0.0, float(getattr(self.cfg, "fixed_slot_frac", 0) or 0))
        if fixed_frac > 0:
            each = self._margin_budget(eq_total, avail=avail, n_pending=1, bj01_wave=True)
            return {str(inst): float(each) for inst, _p, _r, _s in pending}

        plan_side: dict[str, int] = {}
        for side, _cap, sp in pick_jobs or []:
            s = str(side or "").lower()
            plan_side[s] = plan_side.get(s, 0) + len(list(sp or []))
        n_plan = int(sum(plan_side.values()))
        if n_plan <= 0:
            # No plan rows — fall back to equal split on pending.
            each = self._margin_budget(
                eq_total,
                avail=avail,
                n_pending=max(1, len(pending)),
                bj01_wave=True,
            )
            return {str(inst): float(each) for inst, _p, _r, _s in pending}

        pend_side: dict[str, list[str]] = {}
        for inst, _p, _r, side in pending:
            s = str(side or "").lower()
            pend_side.setdefault(s, []).append(str(inst))

        wave = free * 0.95 * soft_mult
        out: dict[str, float] = {}
        for side, insts in pend_side.items():
            n_side_plan = int(plan_side.get(side, 0) or 0)
            if n_side_plan <= 0:
                n_side_plan = len(insts)
            side_budget = wave * (float(n_side_plan) / float(n_plan))
            side_budget = min(side_budget, free * 0.90)
            if side_budget < 1.0 or not insts:
                for inst in insts:
                    out[inst] = 0.0
                continue
            each = side_budget / float(len(insts))
            if cap > 0:
                each = min(each, cap)
            for inst in insts:
                out[inst] = max(0.0, float(each))

        # Exchange safety: one snapshot clamp (equal across pending).
        if not self.cfg.dry_run and out:
            if avail is None:
                av = self._avail_usdt()
            else:
                av = float(avail)
            n = max(1, len(out))
            if av > 0:
                exch_each = (av * 0.90) / float(n)
                for inst, m in list(out.items()):
                    if exch_each + 1e-9 < m:
                        log.info(
                            "size plan bj01 side: BT margin %.2f > availEq*0.90/n %.2f "
                            "— clamp %s (free=%.2f n_plan=%s pending=%s)",
                            m,
                            exch_each,
                            inst,
                            free,
                            n_plan,
                            n,
                        )
                        out[inst] = max(0.0, float(exch_each))
        return out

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
        raw = (margin * float(self.cfg.lever)) / (last * ct_val)
        capped = self._cap_order_sz(inst_id, raw)
        if capped <= 0:
            log.info(
                "skip size %s: raw=%.6f below lot after floor (minSz=%s lot=%s)",
                inst_id,
                raw,
                min_sz,
                meta.get("lotSz"),
            )
            return 0
        if abs(capped - raw) > 1e-6:
            log.info("floor order sz %s %.6f -> %s", inst_id, raw, capped)
        return capped

    def _round_px(self, inst_id: str, px: float) -> float:
        meta = self._inst_meta(inst_id)
        tick = float(meta.get("tickSz") or 0.0001)
        if tick <= 0:
            return px
        return round(round(px / tick) * tick, 10)

    def _fmt_px(self, inst_id: str, px: float) -> str:
        """Decimal string for OKX trigger prices (no scientific notation)."""
        rounded = self._round_px(inst_id, px)
        meta = self._inst_meta(inst_id)
        tick = float(meta.get("tickSz") or 0.0001)
        if tick >= 1:
            dec = 0
        else:
            tick_s = f"{tick:.16f}".rstrip("0")
            dec = len(tick_s.partition(".")[2]) if "." in tick_s else 8
        text = f"{rounded:.{dec}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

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

    def _entry_block_last_active(self, now: Optional[datetime] = None) -> bool:
        """True when BJ clock is in the last entry_block_last_sec of the hour."""
        sec = int(getattr(self.cfg, "entry_block_last_sec", 0) or 0)
        if sec <= 0:
            return False
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        elapsed = int(dt.minute) * 60 + int(dt.second)
        return elapsed >= (3600 - sec)

    def _sim_raw(self) -> str:
        return (os.getenv("D_SIM_ORDER_HOUR") or "").strip().lower()

    def _sim_all_hours(self) -> bool:
        return self._sim_raw() in {"all", "*", "sim"}

    def _bj01_hours(self) -> tuple[int, ...]:
        hours = [
            int(x) % 24
            for x in (getattr(self.cfg, "bj01_entry_hours", None) or (0, 1))
        ]
        if self._sim_all_hours():
            return tuple(range(24))
        raw = self._sim_raw()
        if raw:
            try:
                sim = int(raw) % 24
            except Exception:
                sim = None
            if sim is not None and sim not in hours:
                hours.append(sim)
        return tuple(hours)

    def _sim_order_now(self) -> bool:
        """This hour logs the order and does not send it (D_SIM_ORDER_HOUR).

        A single hour sims only that hour. ``all`` sims every hour except the
        book's real entry hours (0 and 1), which still send. ``sim`` (GUI
        模拟启动) sims every hour, including 0 and 1.
        """
        raw = self._sim_raw()
        if not raw:
            return False
        if raw == "sim":
            return True
        hour = int(datetime.now(BJ).hour)
        if self._sim_all_hours():
            real = {
                int(x) % 24
                for x in (getattr(self.cfg, "bj01_entry_hours", None) or (0, 1))
            }
            return hour not in real
        try:
            sim = int(raw) % 24
        except Exception:
            return False
        return hour == sim

    def _bj01_entry_hour(self, hour: int) -> bool:
        if not self._bj01_rev_on():
            return False
        return int(hour) % 24 in self._bj01_hours()

    def _read_usdt_balance(self) -> tuple[float, float]:
        """One balance call. Returns (totalEq, availEq). avail is -1 if missing."""
        eq = 0.0
        avail = -1.0
        try:
            bal = self.client.get_balance("USDT")
        except Exception as e:
            log.warning("entry prep balance: %s", e)
            prev = float(getattr(self, "_last_equity", 0.0) or 0.0)
            return prev, -1.0
        for d in bal.get("data") or []:
            te = d.get("totalEq")
            if te not in (None, ""):
                try:
                    eq = float(te)
                except Exception:
                    eq = 0.0
            if eq <= 0:
                for det in d.get("details") or []:
                    if det.get("ccy") != "USDT":
                        continue
                    try:
                        eq = float(det.get("eq") or det.get("availEq") or 0)
                    except Exception:
                        eq = 0.0
                    break
            for det in d.get("details") or []:
                if det.get("ccy") != "USDT":
                    continue
                for key in ("availEq", "availBal"):
                    raw = det.get(key)
                    if raw not in (None, ""):
                        try:
                            avail = max(0.0, float(raw))
                        except Exception:
                            avail = -1.0
                        break
                break
            if avail < 0:
                raw = d.get("availEq")
                if raw not in (None, ""):
                    try:
                        avail = max(0.0, float(raw))
                    except Exception:
                        avail = -1.0
            break
        if eq > 0:
            self._last_equity = eq
        elif float(getattr(self, "_last_equity", 0.0) or 0.0) > 0:
            eq = float(self._last_equity)
        return eq, avail

    def _warm_swap_meta(self) -> int:
        """Cache SWAP instrument rows so the entry order skips per-coin lookups."""
        try:
            sess = requests.Session()
            sess.trust_env = False
            resp = sess.get(
                f"{PUBLIC}/api/v5/public/instruments",
                params={"instType": "SWAP"},
                timeout=3.0,
            )
            resp.raise_for_status()
            data = resp.json()
            if str(data.get("code", "0")) != "0":
                raise RuntimeError(data.get("msg") or data.get("code"))
        except Exception as e:
            log.warning("entry prep instruments: %s", e)
            return 0
        n = 0
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            inst = str(row.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            self._inst_cache[inst] = row
            n += 1
        return n

    def _entry_prep_is_fresh(self, hour_key: str) -> bool:
        with self._entry_prep_lock:
            if str(self._entry_prep_hour or "") != str(hour_key or ""):
                return False
            age = time.time() - float(self._entry_prep_mono or 0.0)
            return 0.0 <= age <= 30.0 and float(self._entry_prep_eq or 0.0) > 0

    def take_entry_prep(self, hour_key: str) -> tuple[float, float] | None:
        """One-shot fresh snapshot for this hour. None → tick fetches live."""
        with self._entry_prep_lock:
            if str(self._entry_prep_hour or "") != str(hour_key or ""):
                return None
            age = time.time() - float(self._entry_prep_mono or 0.0)
            eq = float(self._entry_prep_eq or 0.0)
            if not (0.0 <= age <= 30.0 and eq > 0):
                return None
            avail = float(self._entry_prep_avail)
            self._entry_prep_mono = 0.0
            return eq, avail

    def prep_entry_peers(self, hour_open: datetime) -> None:
        """Prep every account before the hour. One instrument list, then copy."""
        peers = list(getattr(self, "_entry_prep_peers", None) or [self])
        if self not in peers:
            peers = [self, *peers]
        threads: list[threading.Thread] = []
        for i, tr in enumerate(peers):
            threads.append(
                threading.Thread(
                    target=tr.prep_entry_account,
                    args=(hour_open,),
                    kwargs={"warm_meta": i == 0},
                    name=f"board-entry-prep-{i}",
                    daemon=True,
                )
            )
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=8.0)
        cache = getattr(peers[0], "_inst_cache", None)
        for tr in peers[1:]:
            tr.adopt_inst_cache(cache)

    def prep_entry_account(
        self, hour_open: datetime, *, force: bool = False, warm_meta: bool = True
    ) -> None:
        """Positions, balance, and instrument meta for an upcoming bj01 hour.

        Started at T−20s so :00 can reuse eq/avail (``take_entry_prep`` ≤30s).
        """
        if hour_open.tzinfo is None:
            hour_open = hour_open.replace(tzinfo=BJ)
        else:
            hour_open = hour_open.astimezone(BJ)
        hour_open = hour_open.replace(minute=0, second=0, microsecond=0)
        if not self._bj01_entry_hour(hour_open.hour):
            return
        if warm_meta:
            try:
                self._warm_bj_day_opens()
            except Exception as e:
                log.warning("entry prep day open: %s", e)
            try:
                _, hts = _bj_hour_open_ms(hour_open)
                self._warm_entry_loose_snap(int(hts))
            except Exception as e:
                log.warning("entry prep loose snap: %s", e)
        hk, _ = _bj_hour_open_ms(hour_open)
        wave = f"{hour_open.strftime('%Y-%m-%d')}:{int(hour_open.hour)}"
        if wave in set(self.state.bj01_waves_done or []):
            return
        with self._entry_prep_run:
            if not force and self._entry_prep_is_fresh(hk):
                return
            t0 = time.time()
            try:
                self._sync_open_from_exchange()
            except Exception as e:
                log.warning("entry prep sync: %s", e)
            try:
                self._cancel_foreign_pending_orders()
            except Exception as e:
                log.warning("entry prep pending: %s", e)
            try:
                self._flatten_foreign_positions()
            except Exception as e:
                log.warning("entry prep flatten: %s", e)
            if not self._pos_mode_ok:
                self._refresh_account_mode()
            n_meta = self._warm_swap_meta() if warm_meta else len(self._inst_cache)
            eq, avail = self._read_usdt_balance()
            with self._entry_prep_lock:
                self._entry_prep_hour = hk
                self._entry_prep_mono = time.time()
                self._entry_prep_eq = float(eq)
                self._entry_prep_avail = float(avail)
            log.info(
                "BOARD entry prep hour=%s eq=%.4f avail=%.4f inst=%d sec=%.2f",
                hk,
                eq,
                avail,
                n_meta,
                time.time() - t0,
            )

    def _bj01_wave_pending(self, now: datetime | None = None) -> bool:
        """This BJ hour is a bj01 entry hour and the wave has not been sent."""
        if not self._bj01_rev_on():
            return False
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        h = int(dt.hour)
        if h not in self._bj01_hours():
            return False
        wave = f"{dt.strftime('%Y-%m-%d')}:{h}"
        return wave not in set(self.state.bj01_waves_done or [])

    def _entry_disk_quiet(self, now: datetime | None = None) -> bool:
        """True while an entry is about to be sent. Disk scans wait."""
        if self._disk_hold_for_order:
            return True
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        if self._bj01_wave_pending(dt):
            return True
        nxt = dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        if self._bj01_entry_hour(nxt.hour):
            left = (nxt - dt).total_seconds()
            if 0 < left <= 180:
                return True
        return False

    def _live_ticker_top_n_insts(self, *, long_board: bool = False) -> set[str]:
        """TopN for block_last soft gate (membership only).

        board_rank_1h: use **hour-frozen** open-Nh board (BT then-liquidity pool),
        not a mid-hour ticker rebake. Legacy ticker mode: snap tickers once.
        """
        cache_attr = "_tick_live_top_n_long" if long_board else "_tick_live_top_n_short"
        cached = getattr(self, cache_attr, None)
        if isinstance(cached, set):
            return cached
        rets: dict[str, float] = {}
        try:
            if bool(getattr(self.cfg, "board_rank_1h", False)):
                fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
                rets = dict(fr.get("rets") or {})
                if not rets:
                    # Freeze not ready — fail closed (same as empty ticker snap).
                    setattr(self, cache_attr, set())
                    return set()
            else:
                board = self._snap_board_fast()
                rets = dict(board.get("rets") or {})
        except Exception as e:
            log.warning("block_last topN snap failed: %s", e)
            setattr(self, cache_attr, set())
            return set()
        if long_board:
            ranked = sorted(rets.items(), key=lambda x: x[1], reverse=True)
        else:
            ranked = sorted(rets.items(), key=lambda x: x[1])
        top_n = max(1, int(self.cfg.top_n))
        deny = self._deny_set()
        max_abs = self._eff_max_abs()
        now_ms = int(time.time() * 1000)
        min_age_on = float(self.cfg.min_list_age_days or 0) > 0
        slice_n: list[str] = []
        for inst, rr in ranked:
            if str(inst) in deny:
                continue
            if min_age_on and self._inst_too_young(str(inst), now_ms):
                continue
            try:
                if abs(float(rr)) >= max_abs:
                    continue
            except Exception:
                continue
            slice_n.append(str(inst))
            if len(slice_n) >= top_n:
                break
        out = set(slice_n)
        setattr(self, cache_attr, out)
        src = "freeze_1h" if bool(getattr(self.cfg, "board_rank_1h", False)) else "ticker"
        log.info(
            "%s %s Top%s (deny/新币/max_abs 顺延) for block_last gate: %s",
            src,
            "long" if long_board else "short",
            top_n,
            [str(i).split("-")[0] for i in slice_n],
        )
        return out

    def _filter_picks_block_last_live(
        self,
        picks: list[tuple[str, float, float]],
        *,
        long_board: bool = False,
    ) -> list[tuple[str, float, float]]:
        """Keep freeze picks that still pass block_last soft TopN (BT freeze / legacy ticker)."""
        live = self._live_ticker_top_n_insts(long_board=long_board)
        kept: list[tuple[str, float, float]] = []
        for inst, px, rr in picks:
            if inst in live:
                kept.append((inst, px, rr))
            else:
                log.info(
                    "block_last skip %s — not on soft TopN (%s)",
                    inst,
                    "long" if long_board else "short",
                )
        return kept

    def _mark_session_done(self, session: str) -> None:
        # no_entry_window: never lock the hour 鈥?TP/绌轰綅鍚庡悓灏忔椂鍙啀寮€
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

    def _leg_side(self, leg: Any) -> str:
        if isinstance(leg, dict):
            s = str(leg.get("side") or "").strip().lower()
        else:
            s = str(getattr(leg, "side", "") or "").strip().lower()
        return "long" if s == "long" else "short"

    def _sl_px(self, entry: float, inst_id: str, side: str = "short") -> float:
        sl = float(self.cfg.sl_pct)
        if str(side).lower() == "long":
            return self._round_px(inst_id, entry * (1.0 - sl))
        return self._round_px(inst_id, entry * (1.0 + sl))

    def _soft_armed(self) -> bool:
        if not bool(self.cfg.daily_sl_soft_enabled):
            return False
        cap = int(self.cfg.daily_sl_soft_cap or 0)
        if cap <= 0:
            return False
        return int(self.state.day_sl_count or 0) >= cap

    def _leg_from_order_row(
        self,
        inst_id: str,
        cid: str,
        row: dict[str, Any],
        *,
        board_last: float,
        session_key: str,
        fallback_sz: int,
        side: str = "short",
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
        # live with zero fill 鈫?still pending; wait for fill sync
        if state == "live" and float(row.get("accFillSz") or 0) <= 0:
            log.warning(
                "place ambiguous %s cid=%s still live unfilled 鈥?treat as open pending",
                inst_id,
                cid,
            )
            # Keep a placeholder so foreign-flatten won't wipe mid-fill
            fill_sz = float(fallback_sz)
        side_s = str(side or "").strip().lower()
        if side_s not in {"long", "short"}:
            ps = str(row.get("posSide") or "").strip().lower()
            if ps in {"long", "short"}:
                side_s = ps
            else:
                side_s = "long" if str(row.get("side") or "").lower() == "buy" else "short"
        sl_px = self._sl_px(entry_px, inst_id, side_s)
        tp_px = self._tp_px(entry_px, inst_id, side_s) or 0.0
        sz_i = float(fill_sz) if float(fill_sz) > 0 else float(fallback_sz)
        log.warning(
            "recovered %s from clOrdId %s sz=%s entry=%s state=%s",
            side_s.upper(),
            inst_id,
            sz_i,
            entry_px,
            state,
        )
        return LegState(
            inst_id,
            cid,
            float(entry_px),
            sl_px,
            sz_i,
            time.time(),
            session_key,
            tp=tp_px,
            side=side_s,
        )

    def _tp_px(self, entry: float, inst_id: str, side: str = "short") -> Optional[float]:
        tp = float(self.cfg.tp_pct or 0.0)
        if tp <= 0 or entry <= 0:
            return None
        if str(side).lower() == "long":
            return self._round_px(inst_id, entry * (1.0 + tp))
        return self._round_px(inst_id, entry * (1.0 - tp))

    def _protect_ord_px(self, inst_id: str, trigger_px: float) -> str:
        """SL child order px: always market (-1). TP uses resting limits, not this path."""
        del inst_id, trigger_px
        return "-1"

    def _tp_limit_stagger_slot_resolved(self) -> int:
        """0-based account slot for TP limit price stagger."""
        raw = getattr(self.cfg, "tp_limit_stagger_slot", -1)
        try:
            slot = int(raw) if raw is not None else -1
        except Exception:
            slot = -1
        if slot >= 0:
            return slot
        aid = str(getattr(self.cfg, "account_id", "") or "").strip()
        if not aid:
            return 0
        stems = _account_env_stems()
        try:
            return stems.index(aid)
        except ValueError:
            # Stable fallback if env file renamed mid-flight
            return sum(ord(c) for c in aid) % max(1, len(stems) or 8)

    def _tp_limit_account_step_ticks(
        self, inst_id: str = "", true_tp: float = 0.0
    ) -> int:
        """Ticks between account TP bases (small book offset only).

        Do NOT widen to full 卤band width: with many accounts that offset ate the
        whole tp% on shorts (high slots pushed buy limits into entry).
        """
        del true_tp  # kept for call-site compat
        spacing = int(getattr(self.cfg, "tp_limit_stagger_ticks", 0) or 0)
        if spacing <= 0:
            return 0
        return spacing

    def _tp_limit_min_profit_pct(self) -> float:
        """Floor profit for TP limits: tp% - band (e.g. 3%-0.5% 鈫?2.5%)."""
        tp = float(getattr(self.cfg, "tp_pct", 0.0) or 0.0)
        if tp <= 0:
            return 0.0
        band = float(getattr(self.cfg, "tp_limit_band_pct", 0.0) or 0.0)
        if band > 0:
            return max(0.0, tp - band)
        return tp

    def _clamp_tp_limit_px(
        self, inst_id: str, entry: float, px: float, side: str = "short"
    ) -> float:
        """Keep TP child limit on the profitable side of entry by 鈮?min profit floor.

        After tick rounding, short limits can jump *toward* entry and fall under the
        floor (then every poll cancel+reattach). Nudge one+ ticks toward profit.
        """
        entry_f = float(entry or 0.0)
        px_f = float(px or 0.0)
        if entry_f <= 0 or px_f <= 0:
            return self._round_px(inst_id, px_f) if px_f > 0 else px_f
        min_p = self._tp_limit_min_profit_pct()
        if min_p <= 0:
            return self._round_px(inst_id, px_f)
        side_s = "long" if str(side).lower() == "long" else "short"
        tick = float(self._tick_sz(inst_id) or 0.0)
        if side_s == "long":
            floor = entry_f * (1.0 + min_p)
            out = self._round_px(inst_id, max(px_f, floor))
            # Round-down can leave profit < floor 鈥?step up
            for _ in range(8):
                if out <= 0:
                    break
                if (out - entry_f) / entry_f + 1e-12 >= min_p:
                    break
                if tick <= 0:
                    break
                out = self._round_px(inst_id, out + tick)
            return out
        # short: buy limit must stay 鈮?entry*(1-min_p)
        ceil_px = entry_f * (1.0 - min_p)
        out = self._round_px(inst_id, min(px_f, ceil_px))
        # Round-up can leave profit < floor 鈥?step down (more profit)
        for _ in range(8):
            if out <= 0:
                break
            if (entry_f - out) / entry_f + 1e-12 >= min_p:
                break
            if tick <= 0:
                break
            out = self._round_px(inst_id, out - tick)
        return out

    def _tp_limit_stagger_delta(
        self, inst_id: str, true_tp: float = 0.0, side: str = "short"
    ) -> float:
        """Price delta applied only to TP limit ordPx (not trigger / SL).

        Sign is profit-aware: higher account slot fans away from entry
        (long 鈫?higher sell px; short 鈫?lower buy px).
        """
        spacing = self._tp_limit_account_step_ticks(inst_id, true_tp)
        if spacing <= 0 or not bool(getattr(self.cfg, "tp_sl_limit_ord", True)):
            return 0.0
        stems = _account_env_stems()
        n = max(len(stems), 1)
        slot = self._tp_limit_stagger_slot_resolved()
        # Integer tick ranks (avoid half-tick rounding collisions across accounts)
        center = (n - 1) // 2
        tick = self._tick_sz(inst_id)
        delta = float(slot - center) * float(spacing) * tick
        if str(side).lower() != "long":
            delta = -delta
        return delta
    def _lot_sz(self, inst_id: str) -> float:
        try:
            lot = float(self._inst_meta(inst_id).get("lotSz") or 1.0)
        except Exception:
            lot = 1.0
        return lot if lot > 0 else 1.0

    def _tp_size_slices(
        self, inst_id: str, total: float, n: Optional[int] = None
    ) -> list[float]:
        """Split position into N size parts for TP limit ladder (lot-aligned)."""
        n_use_cfg = int(n) if n is not None else int(
            getattr(self.cfg, "tp_limit_split_n", 1) or 1
        )
        if n_use_cfg <= 1 or float(total) <= 0:
            return [float(total)]
        if not bool(getattr(self.cfg, "tp_sl_limit_ord", True)):
            return [float(total)]
        lot = self._lot_sz(inst_id)
        # Prefer integer contract counts when sz>=1 (matches place body formatting)
        if float(total) >= 1.0 - 1e-12:
            units = max(1, int(round(float(total))))
            n_parts = min(n_use_cfg, units)
            base, rem = divmod(units, n_parts)
            out: list[float] = []
            for i in range(n_parts):
                u = base + (1 if i < rem else 0)
                if u > 0:
                    out.append(float(u))
            return out or [float(total)]
        # Sub-1 contract: split by lotSz steps
        units = max(1, int(round(float(total) / lot)))
        n_parts = min(n_use_cfg, units)
        base, rem = divmod(units, n_parts)
        out = []
        for i in range(n_parts):
            u = base + (1 if i < rem else 0)
            if u > 0:
                out.append(round(u * lot, 12))
        return out or [float(total)]

    def _tp_limit_ladder_px_list(
        self,
        inst_id: str,
        true_tp: float,
        n_want: int,
        side: str = "short",
    ) -> list[float]:
        """Unique limit prices across 卤band around tp% (tick-unique, account-staggered)."""
        if not bool(getattr(self.cfg, "tp_sl_limit_ord", True)):
            return []
        n_want = max(1, int(n_want))
        side_s = "long" if str(side).lower() == "long" else "short"
        band = float(getattr(self.cfg, "tp_limit_band_pct", 0.0) or 0.0)
        tp = float(getattr(self.cfg, "tp_pct", 0.0) or 0.0)
        tick = self._tick_sz(inst_id)
        stagger = self._tp_limit_stagger_delta(
            inst_id, float(true_tp), side=side_s
        )
        entry_est = 0.0
        if tp > 0 and tp < 0.999 and float(true_tp) > 0:
            if side_s == "long":
                entry_est = float(true_tp) / (1.0 + tp)
            else:
                entry_est = float(true_tp) / max(1e-12, 1.0 - tp)

        def _finalize(raw: list[float]) -> list[float]:
            out_f: list[float] = []
            seen_f: set[int] = set()
            for px0 in raw:
                px = (
                    self._clamp_tp_limit_px(inst_id, entry_est, px0, side_s)
                    if entry_est > 0
                    else self._round_px(inst_id, px0)
                )
                key = int(round(px / tick))
                if key in seen_f:
                    continue
                seen_f.add(key)
                out_f.append(px)
            return out_f

        if band > 0 and tp > 0 and tp < 0.999 and entry_est > 0:
            lo_p = max(1e-8, tp - band)
            hi_p = tp + band
            if side_s == "long":
                a = entry_est * (1.0 + lo_p) + stagger
                b = entry_est * (1.0 + hi_p) + stagger
            else:
                # higher profit 鈫?lower buy px
                a = entry_est * (1.0 - hi_p) + stagger
                b = entry_est * (1.0 - lo_p) + stagger
            lo_px = min(a, b)
            hi_px = max(a, b)
            span_ticks = max(0, int(round((hi_px - lo_px) / tick)))
            n_use = min(n_want, span_ticks + 1)
            if n_use <= 1:
                return _finalize([(lo_px + hi_px) / 2.0])
            raw: list[float] = []
            for i in range(n_use):
                frac = float(i) / float(n_use - 1)
                raw.append(lo_px + (hi_px - lo_px) * frac)
            out = _finalize(raw)
            if out:
                return out
        # Fallback: adjacent ticks around true TP
        base = float(true_tp) + stagger
        if n_want <= 1:
            return _finalize([base])
        spacing = max(1, int(getattr(self.cfg, "tp_limit_split_ticks", 1) or 1))
        center = (n_want - 1) // 2
        raw = [
            base + float(i - center) * float(spacing) * tick for i in range(n_want)
        ]
        return _finalize(raw) or _finalize([base])
    def _tp_limit_slice_ord_px(
        self,
        inst_id: str,
        true_tp: float,
        slice_i: int,
        n_slices: int,
        side: str = "short",
    ) -> str:
        """Single-slice helper (tests / fallback)."""
        ladder = self._tp_limit_ladder_px_list(inst_id, true_tp, max(1, n_slices), side)
        if not ladder:
            return "-1"
        i = min(max(0, int(slice_i)), len(ladder) - 1)
        return self._fmt_px(inst_id, ladder[i])

    def _tp_protect_ord_px(
        self, inst_id: str, true_tp: float, side: str = "short"
    ) -> str:
        """TP child limit: account stagger only (single-slice / fallback)."""
        return self._tp_limit_slice_ord_px(inst_id, true_tp, 0, 1, side=side)

    def _chase_protect_on(self) -> bool:
        return bool(getattr(self.cfg, "tp_sl_limit_ord", True)) and bool(
            getattr(self.cfg, "tp_sl_trigger_chase", False)
        )

    def _soft_sl_on(self) -> bool:
        """Legacy software SL (poll + flatten). Default off."""
        return bool(getattr(self.cfg, "sl_soft_market", False))

    def _use_split_protect(self) -> bool:
        """TP as resting reduce-only limits + exchange SL conditional (market)."""
        if bool(getattr(self.cfg, "tp_sl_limit_ord", True)) and float(
            self.cfg.tp_pct or 0.0
        ) > 0:
            return True
        if self._chase_protect_on():
            return True
        return int(getattr(self.cfg, "tp_limit_split_n", 1) or 1) > 1 and bool(
            getattr(self.cfg, "tp_sl_limit_ord", True)
        )

    def _place_tp_limit_order(
        self,
        inst_id: str,
        *,
        side: str,
        px: str,
        sz: float,
        tag: str,
    ) -> bool:
        """Resting reduce-only TP limit (no trigger)."""
        if self.cfg.dry_run:
            log.info("[dry] %s limit %s px=%s sz=%s", tag, inst_id, px, sz)
            return True
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        # Match open-order sizing: lotSz grid, never int-truncate 9.47→9
        sz_s = self._fmt_sz(inst_id, float(sz))
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.cfg.td_mode,
            "side": close_side,
            "ordType": "limit",
            "px": str(px),
            "sz": sz_s,
            "reduceOnly": True,
            "clOrdId": self._new_cl_ord_id("tp"),
        }
        if self._pos_mode == "long_short_mode":
            body["posSide"] = side_s
        try:
            resp = self.client.place_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                log.warning(
                    "%s limit sCode=%s %s px=%s sz=%s",
                    tag,
                    sc,
                    row.get("sMsg") or row,
                    px,
                    sz_s,
                )
                return False
            log.info(
                "%s limit ok %s px=%s sz=%s",
                tag,
                inst_id,
                px,
                sz_s,
            )
            return True
        except Exception as e:
            log.warning("%s limit place failed: %s", tag, e)
            return False

    def _tick_sz(self, inst_id: str) -> float:
        try:
            tick = float(self._inst_meta(inst_id).get("tickSz") or 0.0001)
        except Exception:
            tick = 0.0001
        return tick if tick > 0 else 0.0001

    def _armed_tp_trigger(
        self, inst_id: str, last: float, true_tp: float, side: str,
        entry: float = 0.0,
    ) -> float:
        """TP trigger pulled toward last so a small favorable move rests the limit.

        Never arm inside the first ~0.5% (or half of tp%) of profit 鈥?otherwise a
        fresh short arms at 鈮坋ntry, fires instantly, and chase 'past TP' can
        market-flatten before the true 3% limit ever matters.
        """
        tick = self._tick_sz(inst_id)
        last_f = float(last or 0.0)
        true_f = float(true_tp or 0.0)
        if last_f <= 0 or true_f <= 0:
            return true_f
        gap = max(tick, abs(last_f) * 5e-5)
        side_s = "long" if str(side).lower() == "long" else "short"
        tp_pct = float(getattr(self.cfg, "tp_pct", 0.0) or 0.0)
        min_arm = max(0.005, tp_pct * 0.5) if tp_pct > 0 else 0.005
        entry_f = float(entry or 0.0)
        if entry_f <= 0 and tp_pct > 0 and tp_pct < 0.999:
            # Recover entry from true TP when caller omitted it
            if side_s == "long":
                entry_f = true_f / (1.0 + tp_pct)
            else:
                entry_f = true_f / max(1e-12, 1.0 - tp_pct)
        if side_s == "long":
            armed = last_f + gap
            armed = min(true_f, armed)
            if entry_f > 0:
                floor = entry_f * (1.0 + min_arm)
                armed = max(armed, floor)
            return self._round_px(inst_id, armed)
        armed = last_f - gap
        armed = max(true_f, armed)
        if entry_f > 0:
            ceil_px = entry_f * (1.0 - min_arm)
            armed = min(armed, ceil_px)
            # Keep trigger on the profitable side of entry
            armed = min(armed, entry_f - gap)
        return self._round_px(inst_id, max(true_f, armed))

    def _last_through_true_tp(
        self, last: float, true_tp: float, side: str
    ) -> bool:
        """True only when last has actually crossed the real TP price."""
        last_f = float(last or 0.0)
        true_f = float(true_tp or 0.0)
        if last_f <= 0 or true_f <= 0:
            return False
        if str(side).lower() == "long":
            return last_f >= true_f - 1e-12
        return last_f <= true_f + 1e-12

    def _last_through_sl(self, last: float, sl_px: float, side: str) -> bool:
        """True when last has crossed SL (short: last>=sl; long: last<=sl)."""
        last_f = float(last or 0.0)
        sl_f = float(sl_px or 0.0)
        if last_f <= 0 or sl_f <= 0:
            return False
        if str(side).lower() == "long":
            return last_f <= sl_f + 1e-12
        return last_f >= sl_f - 1e-12

    def _attach_protect(
        self, entry: float, inst_id: str, side: str = "short"
    ) -> list[dict[str, str]]:
        """Attach OCO only when not using split protect (direct TP limits / chase / split_n)."""
        if self._chase_protect_on():
            return []
        # Direct TP limits + SL conditional 鈥?place after fill
        if self._use_split_protect():
            return []
        sl_px = self._sl_px(entry, inst_id, side)
        algo: dict[str, str] = {
            "slTriggerPx": self._fmt_px(inst_id, sl_px),
            "slOrdPx": self._protect_ord_px(inst_id, sl_px),
            "slTriggerPxType": "last",
        }
        tp_px = self._tp_px(entry, inst_id, side)
        if tp_px is not None:
            algo["tpTriggerPx"] = self._fmt_px(inst_id, tp_px)
            algo["tpOrdPx"] = self._tp_protect_ord_px(inst_id, float(tp_px), side)
            algo["tpTriggerPxType"] = "last"
        return [algo]

    def _protective_algo_body(
        self,
        inst_id: str,
        entry: float,
        sz: float,
        *,
        sl_px: float,
        tp_px: Optional[float],
        side: str = "short",
        tp_trigger: Optional[float] = None,
        sl_only: bool = False,
        tp_only: bool = False,
        tp_ord_px: Optional[str] = None,
    ) -> dict[str, Any]:
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        # SOXL-class lotSz<1: int(sz) made cover 9 < exch 9.47 → emergency flatten
        sz_s = self._fmt_sz(inst_id, float(sz))
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.cfg.td_mode,
            "side": close_side,
            "sz": sz_s,
            "reduceOnly": True,
        }
        if self._pos_mode == "long_short_mode":
            body["posSide"] = side_s

        if tp_only:
            tpt = float(tp_trigger) if tp_trigger is not None else float(tp_px or 0)
            body["ordType"] = "conditional"
            body["tpTriggerPx"] = self._fmt_px(inst_id, tpt)
            if tp_ord_px is not None:
                body["tpOrdPx"] = str(tp_ord_px)
            else:
                body["tpOrdPx"] = self._tp_protect_ord_px(
                    inst_id, float(tp_px or tpt), side_s
                )
            body["tpTriggerPxType"] = "last"
            return body
        if sl_only:
            body["ordType"] = "conditional"
            body["slTriggerPx"] = self._fmt_px(inst_id, float(sl_px))
            body["slOrdPx"] = self._protect_ord_px(inst_id, float(sl_px))
            body["slTriggerPxType"] = "last"
            return body

        use_oco = tp_px is not None and float(tp_px) > 0 and not self._chase_protect_on()
        body["ordType"] = "oco" if use_oco else "conditional"
        body["slTriggerPx"] = self._fmt_px(inst_id, sl_px)
        body["slOrdPx"] = self._protect_ord_px(inst_id, float(sl_px))
        body["slTriggerPxType"] = "last"
        if use_oco or (tp_px is not None and float(tp_px) > 0):
            tpt = float(tp_trigger) if tp_trigger is not None else float(tp_px)
            body["tpTriggerPx"] = self._fmt_px(inst_id, tpt)
            if tp_ord_px is not None:
                body["tpOrdPx"] = str(tp_ord_px)
            else:
                body["tpOrdPx"] = self._tp_protect_ord_px(
                    inst_id, float(tp_px), side_s
                )
            body["tpTriggerPxType"] = "last"
        return body

    def _place_algo_body(self, body: dict[str, Any], *, tag: str) -> bool:
        try:
            resp = self.client.place_algo_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                log.warning(
                    "%s algo sCode=%s %s body=%s",
                    tag,
                    sc,
                    row.get("sMsg") or row,
                    {k: body.get(k) for k in ("ordType", "tpTriggerPx", "tpOrdPx", "slTriggerPx", "slOrdPx", "sz")},
                )
                return False
            log.info(
                "%s algo ok %s sz=%s tpTrig=%s tpOrd=%s slTrig=%s slOrd=%s",
                tag,
                body.get("instId"),
                body.get("sz"),
                body.get("tpTriggerPx"),
                body.get("tpOrdPx"),
                body.get("slTriggerPx"),
                body.get("slOrdPx"),
            )
            return True
        except Exception as e:
            log.warning("%s algo place failed: %s", tag, e)
            return False

    def _place_split_protect(
        self,
        inst_id: str,
        entry: float,
        sz: float,
        *,
        sl_px: float,
        tp_px: Optional[float],
        side: str = "short",
        last: Optional[float] = None,
    ) -> bool:
        """TP = resting reduce-only limits; SL = exchange conditional with market (-1).

        Returns True if SL algo placed (or soft legacy skipped) and TP attempts did not
        all fail when TP was requested.
        """
        side_s = "long" if str(side).lower() == "long" else "short"
        last_px = float(last) if last and float(last) > 0 else float(entry)
        chase = self._chase_protect_on()
        tp_ok = True
        tp_wanted = tp_px is not None and float(tp_px) > 0
        if tp_wanted:
            n_want = int(getattr(self.cfg, "tp_limit_split_n", 1) or 1)
            ladder = self._tp_limit_ladder_px_list(
                inst_id, float(tp_px), n_want, side_s
            )
            if not ladder:
                ladder = [float(tp_px)]
            slices = self._tp_size_slices(inst_id, float(sz), n=len(ladder))
            n_sl = min(len(slices), len(ladder))
            slices = slices[:n_sl]
            n_ok = 0
            if chase:
                armed = self._armed_tp_trigger(
                    inst_id, last_px, float(tp_px), side_s, entry=float(entry)
                )
                for i, part in enumerate(slices):
                    ord_px = self._fmt_px(inst_id, ladder[i])
                    body_tp = self._protective_algo_body(
                        inst_id,
                        entry,
                        part,
                        sl_px=sl_px,
                        tp_px=float(tp_px),
                        side=side_s,
                        tp_trigger=armed,
                        tp_only=True,
                        tp_ord_px=ord_px,
                    )
                    tag = "protect-TP" if n_sl <= 1 else f"protect-TP[{i + 1}/{n_sl}]"
                    if self._place_algo_body(body_tp, tag=tag):
                        n_ok += 1
            else:
                for i, part in enumerate(slices):
                    ord_px = self._fmt_px(inst_id, ladder[i])
                    tag = "protect-TP" if n_sl <= 1 else f"protect-TP[{i + 1}/{n_sl}]"
                    if self._place_tp_limit_order(
                        inst_id,
                        side=side_s,
                        px=ord_px,
                        sz=float(part),
                        tag=tag,
                    ):
                        n_ok += 1
            tp_ok = n_ok > 0
            if not tp_ok:
                log.error(
                    "protect-TP ALL failed %s %s (n=%d) 鈥?position may lack TP",
                    side_s,
                    inst_id,
                    n_sl,
                )
        # Soft tick is unwired: always hang exchange market SL (ignore soft skip).
        if self._soft_sl_on():
            log.warning(
                "sl_soft_market ignored 鈥?placing exchange market SL %s %s",
                side_s,
                inst_id,
            )
        body_sl = self._protective_algo_body(
            inst_id,
            entry,
            sz,
            sl_px=sl_px,
            tp_px=None,
            side=side_s,
            sl_only=True,
        )
        sl_ok = self._place_algo_body(body_sl, tag="protect-SL")
        if not sl_ok:
            log.error(
                "protect-SL failed %s %s sl=%s 鈥?position may be naked on SL",
                side_s,
                inst_id,
                sl_px,
            )
        return bool(sl_ok and (tp_ok or not tp_wanted))

    def _last_px_inst(self, inst_id: str) -> float:
        try:
            row = (
                self._public_get(
                    "/api/v5/market/ticker", {"instId": inst_id}, retries=1, timeout=6.0
                ).get("data")
                or [{}]
            )[0]
            last = float(row.get("last") or 0)
            return last if last > 0 else 0.0
        except Exception:
            return 0.0

    def _closed_1m_bar(
        self, inst: str
    ) -> tuple[int, float, float, float, float] | None:
        """Last fully finished 1m bar (ts, open, high, low, close).

        The forming bar is skipped. Cached for the current clock minute.
        Decision marks (majors, divx, underwater flats) and the trail minute
        sample use this. Order fills stay ticker.
        """
        inst_s = str(inst or "")
        if not inst_s:
            return None
        now_ms = int(time.time() * 1000)
        minute = (now_ms // 60_000) * 60_000
        cache = getattr(self, "_closed_1m_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._closed_1m_cache = cache
        hit = cache.get(inst_s)
        if isinstance(hit, tuple) and len(hit) == 2 and int(hit[0]) == minute:
            return hit[1]
        key = (inst_s, minute)
        with self._closed_1m_flight_lock:
            slot = self._closed_1m_flight.get(key)
            if slot is None:
                slot = threading.Event()
                self._closed_1m_flight[key] = slot
                owner = True
            else:
                owner = False
        if not owner:
            slot.wait(3.0)
            hit = cache.get(inst_s)
            if isinstance(hit, tuple) and len(hit) == 2 and int(hit[0]) == minute:
                return hit[1]
            return None
        try:
            best: tuple[int, float, float, float, float] | None = None
            try:
                rows = fetch_tip_candles(inst_s, "1m", limit=3) or []
            except Exception as e:
                log.warning("closed 1m %s: %s", inst_s, e)
                rows = []
            for r in rows:
                try:
                    rt = int(float(r[0]))
                    o = float(r[1])
                    h = float(r[2])
                    l = float(r[3])
                    c = float(r[4])
                except Exception:
                    continue
                if rt + 60_000 > now_ms or c <= 0:
                    continue
                if best is None or rt > best[0]:
                    best = (rt, o, h, l, c)
            if best is not None:
                cache[inst_s] = (minute, best)
            return best
        finally:
            slot.set()
            with self._closed_1m_flight_lock:
                if self._closed_1m_flight.get(key) is slot:
                    self._closed_1m_flight.pop(key, None)

    def _closed_1m_close(self, inst: str) -> float:
        bar = self._closed_1m_bar(inst)
        if not bar:
            return 0.0
        return float(bar[4])

    def _prime_1m_tip(self, inst: str, hour_ts: int = 0) -> None:
        """Preload 1m: request the latest bars only. Keep them in memory.

        Do not read or write the full local 1m file here. Flush runs after the
        hour's order attempt, one coin at a time.
        """
        inst_s = str(inst or "")
        if not inst_s:
            return
        try:
            tip = fetch_tip_candles(inst_s, "1m", limit=12) or []
        except Exception as e:
            log.warning("1m tip prime %s: %s", inst_s, e)
            return
        if not tip:
            return
        pending = getattr(self, "_1m_tip_pending", None)
        if not isinstance(pending, dict):
            pending = {}
            self._1m_tip_pending = pending
        pending[inst_s] = tip
        hts = int(hour_ts or 0)
        prev_h = int(getattr(self, "_1m_tip_pending_hour", 0) or 0)
        if hts > 0 and hts != prev_h:
            self._1m_tip_pending_hour = hts
            self._1m_tip_flush_started = False
        now_ms = int(time.time() * 1000)
        best_c = 0.0
        best_t = -1
        for r in tip:
            try:
                rt = int(float(r[0]))
                c = float(r[4])
            except Exception:
                continue
            if rt + 60_000 > now_ms or c <= 0:
                continue
            if rt > best_t:
                best_t = rt
                best_c = c
        if best_c <= 0:
            return
        cache = getattr(self, "_1m_close_at_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._1m_close_at_cache = cache
        cache[(inst_s, (now_ms // 60_000) * 60_000)] = best_c

    def _kick_1m_tip_flush_after_order(self) -> None:
        """Write primed 1m tips after the order, one file at a time."""
        hour = int(getattr(self, "_1m_tip_pending_hour", 0) or 0)
        pending = getattr(self, "_1m_tip_pending", None)
        if hour <= 0 or not isinstance(pending, dict) or not pending:
            return
        if time.time() * 1000.0 < float(hour):
            return
        if getattr(self, "_1m_tip_flush_started", False):
            return
        self._1m_tip_flush_started = True
        hour_hold = hour

        def _run() -> None:
            t0 = time.time()
            n_ok = 0
            n_all = 0
            idle = 0
            # Keep draining: prime can still be appending if it crossed the hour.
            while time.time() - t0 < 600:
                pending_now = getattr(self, "_1m_tip_pending", None)
                if (
                    not isinstance(pending_now, dict)
                    or int(getattr(self, "_1m_tip_pending_hour", 0) or 0) != hour_hold
                    or not pending_now
                ):
                    idle += 1
                    if n_all > 0 and idle >= 15:
                        break
                    time.sleep(1.0)
                    continue
                idle = 0
                inst, tip = next(iter(pending_now.items()))
                pending_now.pop(inst, None)
                n_all += 1
                try:
                    save_stored_candles(str(inst), "1m", tip or [])
                    n_ok += 1
                except Exception as e:
                    log.warning("1m tip flush %s: %s", inst, e)
                time.sleep(0.3)
            log.info(
                "1m tip flush after order n=%d/%d sec=%.1f",
                n_ok,
                n_all,
                time.time() - t0,
            )

        threading.Thread(
            target=_run, name="board-1m-tip-flush", daemon=True
        ).start()

    def _1m_close_at_or_before(self, inst: str, at_ms: int) -> float:
        """Last fully closed 1m close at or before ``at_ms`` (BT ``_px_1m_mark`` approx)."""
        inst_s = str(inst or "")
        if not inst_s:
            return 0.0
        now_ms = int(time.time() * 1000)
        at = min(int(at_ms), now_ms)
        minute = (at // 60_000) * 60_000
        cache = getattr(self, "_1m_close_at_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._1m_close_at_cache = cache
        ck = (inst_s, minute)
        hit = cache.get(ck)
        if hit is not None:
            return float(hit or 0.0)

        def _best_with_ts(rows: list) -> tuple[float, int]:
            bc, bt = 0.0, -1
            for r in rows or []:
                try:
                    rt = int(float(r[0]))
                    c = float(r[4])
                except Exception:
                    continue
                if rt + 60_000 > at or c <= 0:
                    continue
                if rt > bt:
                    bt = rt
                    bc = c
            return bc, bt

        pending = getattr(self, "_1m_tip_pending", None)
        if isinstance(pending, dict) and pending.get(inst_s):
            best_c, _best_t = _best_with_ts(pending.get(inst_s) or [])
            if best_c > 0:
                cache[ck] = best_c
                return best_c

        # Prefer disk; if newest usable bar is >90s behind ``at``, refresh tip
        # (T−6m prime must not freeze a stale close for hour-open asof).
        lag_m = max(1, int((now_ms - at) // 60_000) + 4)
        limit = min(100, max(8, lag_m + 3))
        try:
            stored = load_stored_candles(inst_s, "1m") or []
        except Exception:
            stored = []
        best_c, best_t = _best_with_ts(stored)
        stale = best_c <= 0 or (best_t >= 0 and (at - (best_t + 60_000)) > 90_000)
        if stale:
            tip: list = []
            try:
                tip = fetch_tip_candles(inst_s, "1m", limit=limit) or []
            except Exception as e:
                log.warning("1m close@ tip %s: %s", inst_s, e)
            if tip:
                try:
                    merged = merge_by_ts(stored, tip) if stored else tip
                    save_stored_candles(inst_s, "1m", merged)
                    best_c, _best_t = _best_with_ts(merged)
                except Exception:
                    best_c, _best_t = _best_with_ts(tip)
        if best_c > 0:
            cache[ck] = best_c
        return best_c

    def _thin_pre_on(self) -> bool:
        return (
            str(getattr(self.cfg, "bj01_thin_mode", "") or "").strip().lower()
            == "skip_mild_thin"
        )

    def _thin_leg_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                str(x.get("inst_id") or "")
                for x in (self.state.open_legs or [])
                if isinstance(x, dict) and str(x.get("inst_id") or "")
            )
        )

    def _thin_1h_cached(self, inst: str, need_ts: int | None) -> list | None:
        with self._thin_lock:
            hour = int(self._thin_1h_hour or 0)
            rows = (self._thin_1h_rows or {}).get(str(inst))
        if not rows or hour <= 0:
            return None
        if need_ts is None:
            return rows
        need = int(need_ts)
        if need < hour - 36 * HOUR_MS or need > hour:
            return None
        return rows

    def _thin_preload_1h(self, hour_open: datetime) -> None:
        """Read 1H tails before the hour so thin/pool does not touch disk at :00."""
        if hour_open.tzinfo is None:
            hour_open = hour_open.replace(tzinfo=BJ)
        else:
            hour_open = hour_open.astimezone(BJ)
        hour_open = hour_open.replace(minute=0, second=0, microsecond=0)
        if not self._bj01_entry_hour(hour_open.hour) or not self._thin_pre_on():
            return
        hour_ts = int(hour_open.timestamp() * 1000)
        insts: list[str] = []
        for _ in range(8):
            insts = self._blag_candidate_insts(hour_ts)
            if len(insts) >= 8:
                break
            if self._hour_end_stop.wait(5):
                return
        if not insts:
            log.warning(
                "BOARD thin 1h hour=%s no names",
                hour_open.strftime("%Y-%m-%dT%H"),
            )
            return
        t0 = time.time()
        found: dict[str, list] = {}

        def _one(inst: str) -> tuple[str, list]:
            try:
                stored = load_stored_candles(inst, "1H") or []
            except Exception as e:
                log.warning("thin 1h %s: %s", inst, e)
                return inst, []
            return inst, _1h_rows_keep_recent(stored, need_ts=hour_ts)

        from concurrent.futures import ThreadPoolExecutor, as_completed

        workers = min(4, max(1, len(insts)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_one, inst) for inst in insts]
            for fut in as_completed(futs):
                try:
                    inst, rows = fut.result()
                except Exception as e:
                    log.warning("thin 1h worker: %s", e)
                    continue
                if rows:
                    found[inst] = rows
        with self._thin_lock:
            self._thin_1h_hour = hour_ts
            self._thin_1h_rows = found
        log.info(
            "BOARD thin 1h hour=%s n=%d/%d sec=%.2f",
            hour_open.strftime("%Y-%m-%dT%H"),
            len(found),
            len(insts),
            time.time() - t0,
        )
        # Only majors — full-universe 1m ensure at preload starved the :00 path.
        try:
            from concurrent.futures import ThreadPoolExecutor, as_completed as _done

            majors = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")

            def _w(inst: str) -> None:
                try:
                    self._prime_1m_tip(inst, int(hour_ts))
                except Exception:
                    pass

            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = [pool.submit(_w, i) for i in majors]
                for fut in _done(futs):
                    try:
                        fut.result()
                    except Exception:
                        pass
        except Exception as e:
            log.warning("thin 1m warm hour_ts=%s: %s", hour_ts, e)
        # Preload lead: disk prime only — do not mark warm_ready. First div
        # runs late (before t59); filter uses primed tips + stale refresh.
        try:
            self._div_entry_warm_for_hour(
                hour_ts, list(insts), mark_ready=False
            )
        except Exception as e:
            log.warning("div_entry warm preload hour_ts=%s: %s", hour_ts, e)
        self._thin_build_from_boundary(hour_ts)

    def _thin_cover_stage(self, hour_ts: int, payload: dict[str, Any] | None) -> None:
        """Fill any stage names the early 1H cache missed. Disk once, before the order."""
        if not self._thin_pre_on() or not isinstance(payload, dict):
            return
        if not bool(payload.get("complete")):
            return
        hour_ts = int(hour_ts)
        try:
            dt = datetime.fromtimestamp(hour_ts / 1000.0, tz=BJ)
        except Exception:
            return
        if not self._bj01_entry_hour(dt.hour):
            return
        names = [str(k) for k in (payload.get("o_nh") or {})]
        if len(names) < 8:
            return
        with self._thin_lock:
            hour = int(self._thin_1h_hour or 0)
            have = dict(self._thin_1h_rows or {}) if hour in (0, hour_ts) else {}
        missing = [n for n in names if n not in have]
        if hour == hour_ts and not missing:
            return
        found: dict[str, list] = {}

        def _one(inst: str) -> tuple[str, list]:
            try:
                stored = load_stored_candles(inst, "1H") or []
            except Exception as e:
                log.warning("thin cover %s: %s", inst, e)
                return inst, []
            return inst, _1h_rows_keep_recent(stored, need_ts=hour_ts)

        from concurrent.futures import ThreadPoolExecutor, as_completed

        workers = min(4, max(1, len(missing)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_one, inst) for inst in missing]
            for fut in as_completed(futs):
                try:
                    inst, rows = fut.result()
                except Exception:
                    continue
                if rows:
                    found[inst] = rows
        with self._thin_lock:
            if int(self._thin_1h_hour or 0) not in (0, hour_ts):
                self._thin_1h_rows = {}
            self._thin_1h_hour = hour_ts
            self._thin_1h_rows.update(found)
            n_have = len(self._thin_1h_rows)
        log.info(
            "BOARD thin 1h cover hour_ts=%s added=%d have=%d",
            hour_ts,
            len(found),
            n_have,
        )

    def _thin_build_from_boundary(self, hour_ts: int) -> None:
        """Rank + skip_mild_thin from the boundary price. Entry tick only reads it."""
        if not self._thin_pre_on():
            return
        hour_ts = int(hour_ts)
        px, src = self._boundary_open_px(hour_ts)
        if src not in {"t59", "h00"}:
            return
        with self._thin_lock:
            pre = self._thin_pre
            if (
                isinstance(pre, dict)
                and int(pre.get("hour_ts") or 0) == hour_ts
                and str(pre.get("src") or "") == src
            ):
                return
            if self._thin_pre_running:
                return
            self._thin_pre_running = True
        t0 = time.time()
        legs = self._thin_leg_ids()
        try:
            rh = int(getattr(self.cfg, "board_rank_h", 6) or 6)
            staged = self._peek_hour_stage(hour_ts, rh)
            if staged is None:
                log.info("BOARD thin prep hour_ts=%s no stage", hour_ts)
                with self._thin_lock:
                    self._thin_pre_fail_ts = hour_ts
                    self._thin_pre_running = False
                return
            min_vol = float(self.cfg.min_vol or 2e6)
            liquid_n = max(12, int(self.cfg.deny_universe_n or 250))
            self._thin_open_hour = hour_ts
            self._thin_open_px = dict(px)
            self._blag_force_hour_ts = hour_ts
            built = self._rank_from_hour_stage(
                staged,
                px,
                hour_ts=hour_ts,
                liquid_n=liquid_n,
                min_vol=min_vol,
            )
            if not _1h_rank_usable(built):
                n_ok = int(
                    (built or {}).get("n_ok")
                    or len((built or {}).get("rets") or {})
                    or 0
                )
                log.info(
                    "BOARD thin prep hour_ts=%s rank unusable n_ok=%s min_ok=%s "
                    "n_o_nh=%s (skip freeze this hour; next hour independent)",
                    hour_ts,
                    n_ok,
                    _1h_rank_min_ok(),
                    len(staged.get("o_nh") or {}),
                )
                with self._thin_lock:
                    self._thin_pre_fail_ts = hour_ts
                    self._thin_pre_running = False
                return
            # Formal write-once freeze for the upcoming hour (disk + next slot).
            # :00 restores sticky — no force_hour_freeze rebake.
            try:
                self._preinstall_entry_freeze_from_rank(hour_ts, built)
                with self._thin_lock:
                    if int(self._thin_pre_fail_ts or 0) == hour_ts:
                        self._thin_pre_fail_ts = 0
            except Exception as e:
                log.warning("BOARD FREEZE preinstall: %s", e)
            self._pool_mem_only = int(self._pool_mem_only) + 1
            self._pool_mem_miss = 0
            try:
                # account_blind: full wave_n, not the leader's remaining slots.
                # 19:00 leader held 2 → n_cap=1 → thin kept only SOXL.
                jobs, skip = self._bj01_build_pick_jobs(
                    built, from_precompute=True, account_blind=True
                )
            finally:
                self._pool_mem_only = max(0, int(self._pool_mem_only) - 1)
            n_miss = int(self._pool_mem_miss or 0)
            rets = dict(built.get("rets") or {})

            def _pack(*, div_pre: bool, div_skip: list[str], jobs_now, skip_now) -> None:
                n_kept = 0
                for _side, _cap, picks in jobs_now or []:
                    n_kept += len(picks or [])
                packed = {
                    "hour_ts": hour_ts,
                    "src": src,
                    "blind": True,
                    "legs": (),
                    "sig": _freeze_rets_sig(rets),
                    "n_rets": len(rets),
                    "jobs": jobs_now,
                    "skip": skip_now,
                    "n_kept": n_kept,
                    "div_entry_pre": bool(div_pre),
                    "div_entry_asof": int(hour_ts),
                    "div_entry_skip": list(div_skip),
                }
                with self._thin_lock:
                    self._thin_pre = packed

            # t59/h00: rebuild pick jobs from true freeze opens (never reuse
            # stage_pre jobs — CAP/NEAR vs STRK 2026-10-11 00:00). div_entry
            # filter: reuse delayed first prestage skip list when present.
            warm_ready = int(getattr(self, "_div_warm_ready_ts", 0) or 0) == int(
                hour_ts
            )
            div_done = False
            dskip_pub: list[str] = []
            jobs_pub = jobs
            skip_pub = skip
            reused = self._apply_first_div_entry_jobs(jobs, hour_ts)
            if reused is not None:
                jobs_pub, dskip_pub = reused
                if not jobs_pub and not skip_pub:
                    skip_pub = "bj01_div_entry_empty"
                div_done = True
                log.info(
                    "BOARD thin div_entry reuse_first hour_ts=%s skip=%s kept=%d "
                    "src=%s",
                    hour_ts,
                    ",".join(
                        x.split("|")[1].split("-")[0] for x in (dskip_pub or [])
                    )
                    or "-",
                    sum(len(sp or []) for _s, _c, sp in (jobs_pub or [])),
                    src,
                )
            elif (warm_ready or int(time.time() * 1000) >= hour_ts) and jobs:
                # Fallback: no first pack — sync filter as before.
                with self._thin_lock:
                    self._thin_div_running = True
                t_div = time.time()
                try:
                    j2, dskip_pub = self._div_entry_filter_jobs(
                        jobs,
                        asof_ms=int(hour_ts),
                        skip_loose=self._div_entry_ignore_loose(hour_ts),
                    )
                    jobs_pub = j2
                    if not j2 and not skip_pub:
                        skip_pub = "bj01_div_entry_empty"
                    div_done = True
                    log.info(
                        "BOARD thin div_entry sync hour_ts=%s skip=%s kept=%d "
                        "sec=%.2f warm_ready=%d src=%s",
                        hour_ts,
                        ",".join(
                            x.split("|")[1].split("-")[0] for x in (dskip_pub or [])
                        )
                        or "-",
                        sum(len(sp or []) for _s, _c, sp in (j2 or [])),
                        time.time() - t_div,
                        1 if warm_ready else 0,
                        src,
                    )
                except Exception as e:
                    log.warning(
                        "BOARD thin div_entry sync hour_ts=%s: %s", hour_ts, e
                    )
                finally:
                    with self._thin_lock:
                        self._thin_div_running = False

            self._blag_build_from_boundary(hour_ts)
            jobs_pub = self._blag_filter_pick_jobs(jobs_pub)
            n_kept = sum(len(sp or []) for _s, _c, sp in (jobs_pub or []))
            _pack(
                div_pre=bool(div_done),
                div_skip=list(dskip_pub),
                jobs_now=jobs_pub,
                skip_now=skip_pub,
            )
            with self._thin_lock:
                self._thin_pre_running = False
            hk, _ = _bj_hour_open_ms(
                datetime.fromtimestamp(hour_ts / 1000.0, tz=BJ)
            )
            log.info(
                "BOARD thin prep hour=%s src=%s n_rets=%d kept=%d skip=%s "
                "miss=%d div_pre=%s sec=%.2f",
                hk,
                src,
                len(rets),
                n_kept,
                skip_pub or "-",
                n_miss,
                bool(div_done),
                time.time() - t0,
            )

            if div_done:
                return

            # Pre-hour cold path only: overlay in background — names published.
            # After :00 the sync branch above always runs (no post-hour warm).
            jobs_bg = jobs_pub
            skip_bg = skip_pub
            with self._thin_lock:
                self._thin_div_running = True

            def _div_overlay() -> None:
                t_div = time.time()
                try:
                    j2, dskip = self._div_entry_filter_jobs(
                        jobs_bg,
                        asof_ms=int(hour_ts),
                        skip_loose=self._div_entry_ignore_loose(hour_ts),
                    )
                    sk = skip_bg
                    if not j2 and not sk:
                        sk = "bj01_div_entry_empty"
                    n2 = sum(len(sp or []) for _s, _c, sp in (j2 or []))
                    log.info(
                        "BOARD thin div_entry pre hour_ts=%s skip=%s kept=%d sec=%.2f",
                        hour_ts,
                        ",".join(
                            x.split("|")[1].split("-")[0] for x in (dskip or [])
                        )
                        or "-",
                        n2,
                        time.time() - t_div,
                    )
                    _pack(
                        div_pre=True,
                        div_skip=list(dskip),
                        jobs_now=j2,
                        skip_now=sk,
                    )
                except Exception as e:
                    log.warning(
                        "BOARD thin div_entry pre hour_ts=%s: %s", hour_ts, e
                    )
                finally:
                    with self._thin_lock:
                        self._thin_div_running = False

            threading.Thread(
                target=_div_overlay,
                name="board-thin-div-overlay",
                daemon=True,
            ).start()
        except Exception as e:
            log.warning("BOARD thin prep hour_ts=%s: %s", hour_ts, e)
            with self._thin_lock:
                self._thin_div_running = False
                self._thin_pre_running = False
        finally:
            self._blag_force_hour_ts = 0
            with self._thin_lock:
                self._thin_pre_running = False

    def _thin_pre_hit(
        self, board: dict[str, Any]
    ) -> tuple[list[tuple[str, int, list]], str | None] | None:
        pre = self._thin_pre if isinstance(self._thin_pre, dict) else None
        if not pre:
            return None
        try:
            _, hour_ts = _bj_hour_open_ms()
        except Exception:
            return None
        if int(pre.get("hour_ts") or 0) != int(hour_ts):
            return None
        # Entry plan must be from t59/h00 freeze opens — not stage_pre.
        src = str(pre.get("src") or "")
        if src not in {"t59", "h00"}:
            return None
        if not pre.get("blind"):
            if self._thin_leg_ids() != tuple(pre.get("legs") or ()):
                log.info("BOARD thin pre stale legs hour_ts=%s", hour_ts)
                return None
        live_sig = _freeze_rets_sig((board or {}).get("rets") or {})
        if not live_sig or live_sig != tuple(pre.get("sig") or ()):
            log.info(
                "BOARD thin pre stale board hour_ts=%s live=%d pre=%d",
                hour_ts,
                len(live_sig),
                len(tuple(pre.get("sig") or ())),
            )
            return None
        log.info(
            "BOARD thin pre hit hour_ts=%s kept=%s skip=%s blind=%s src=%s",
            hour_ts,
            int(pre.get("n_kept") or 0),
            pre.get("skip") or "-",
            bool(pre.get("blind")),
            src,
        )
        return pre.get("jobs") or [], pre.get("skip")

    def _blag_on(self) -> bool:
        return max(0.0, float(getattr(self.cfg, "entry_btc_lag_skip", 0) or 0)) > 0

    def _blag_mins(self) -> int:
        return max(1, int(getattr(self.cfg, "entry_btc_lag_min", 5) or 5))

    def _blag_candidate_insts(self, hour_ts: int) -> list[str]:
        """Names that can reach the hour board, plus BTC."""
        insts: list[str] = []
        try:
            rh = int(getattr(self.cfg, "board_rank_h", 6) or 6)
            staged = self._peek_hour_stage(int(hour_ts), rh)
            if staged:
                insts = [str(k) for k in (staged.get("o_nh") or {})]
        except Exception:
            insts = []
        if len(insts) < 8:
            try:
                prev = datetime.fromtimestamp(
                    (int(hour_ts) - 3_600_000) / 1000.0, tz=BJ
                )
                hk, _ = _bj_hour_open_ms(prev)
                disk = _load_entry_freeze_disk(hk, "1h")
                if disk:
                    insts = [str(k) for k in (disk.get("rets") or {})]
            except Exception:
                pass
        out: list[str] = []
        seen: set[str] = set()
        for raw in insts:
            s = str(raw or "")
            if not s or s in seen:
                continue
            seen.add(s)
            out.append(s)
        btc = "BTC-USDT-SWAP"
        if btc not in seen:
            out.append(btc)
        return out

    @staticmethod
    def _blag_close_before(rows: list, at_ms: int) -> float:
        best_t = -1
        best_c = 0.0
        tail = rows[-40:] if len(rows) > 40 else rows
        for r in tail:
            try:
                rt = int(float(r[0]))
                c = float(r[4])
            except Exception:
                continue
            if c <= 0 or rt + 60_000 > int(at_ms):
                continue
            if rt >= best_t:
                best_t = rt
                best_c = c
        return best_c

    def _blag_prefetch_lookback(self, hour_open: datetime) -> None:
        """Fetch the lookback 1m close before the hour. Numerator comes later."""
        if hour_open.tzinfo is None:
            hour_open = hour_open.replace(tzinfo=BJ)
        else:
            hour_open = hour_open.astimezone(BJ)
        hour_open = hour_open.replace(minute=0, second=0, microsecond=0)
        if not self._bj01_entry_hour(hour_open.hour) or not self._blag_on():
            return
        hour_ts = int(hour_open.timestamp() * 1000)
        with self._blag_lock:
            if self._blag_hour_ts == hour_ts and len(self._blag_lookback) >= 8:
                return
        mins = self._blag_mins()
        at_ms = hour_ts - mins * 60_000
        insts = self._blag_candidate_insts(hour_ts)
        if not insts:
            log.warning("BOARD blag lookback hour=%s no names", hour_open.strftime("%Y-%m-%dT%H"))
            return
        t0 = time.time()

        def _one(inst: str) -> tuple[str, float, list]:
            try:
                rows = fetch_tip_candles(inst, "1m", limit=12) or []
            except Exception as e:
                log.warning("blag 1m %s: %s", inst, e)
                return inst, 0.0, []
            return inst, self._blag_close_before(rows, at_ms), rows

        from concurrent.futures import ThreadPoolExecutor, as_completed

        found: dict[str, float] = {}
        tips: list[tuple[str, list]] = []
        workers = min(8, max(1, len(insts)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_one, inst) for inst in insts]
            for fut in as_completed(futs):
                try:
                    inst, c, rows = fut.result()
                except Exception as e:
                    log.warning("blag 1m worker: %s", e)
                    continue
                if c > 0:
                    found[inst] = c
                if rows:
                    tips.append((inst, rows))
        with self._blag_lock:
            if self._blag_hour_ts != hour_ts:
                self._blag_lookback = {}
                self._blag_hour_ts = hour_ts
            self._blag_lookback.update(found)
        log.info(
            "BOARD blag lookback hour=%s n=%d/%d sec=%.2f",
            hour_open.strftime("%Y-%m-%dT%H"),
            len(found),
            len(insts),
            time.time() - t0,
        )
        self._blag_build_from_boundary(hour_ts)

        def _persist() -> None:
            while self._entry_disk_quiet():
                if self._hour_end_stop.wait(0.5):
                    return
            for inst, rows in tips:
                try:
                    save_stored_candles(inst, "1m", rows)
                except Exception as e:
                    log.warning("blag 1m save %s: %s", inst, e)

        threading.Thread(target=_persist, name="board-blag-save", daemon=True).start()

    def _blag_build_from_boundary(self, hour_ts: int) -> None:
        """Coin return = boundary last / pre-hour lookback close. No 1m HTTP."""
        if not self._blag_on():
            return
        hour_ts = int(hour_ts)
        px, src = self._boundary_open_px(hour_ts)
        if src not in {"t59", "h00"}:
            return
        with self._blag_lock:
            if self._blag_hour_ts != hour_ts:
                return
            look = dict(self._blag_lookback)
            if isinstance(self._blag_pre, dict) and int(self._blag_pre.get("hour_ts") or 0) == hour_ts:
                if str(self._blag_pre.get("src") or "") == src:
                    return
        btc_id = "BTC-USDT-SWAP"
        try:
            btc_now = float(px.get(btc_id) or 0)
            btc_w = float(look.get(btc_id) or 0)
        except Exception:
            return
        if btc_now <= 0 or btc_w <= 0:
            log.warning("BOARD blag prep hour_ts=%s missing btc src=%s", hour_ts, src)
            return
        btc_ret = btc_now / btc_w - 1.0
        rets: dict[str, float] = {}
        for inst, w in look.items():
            if inst == btc_id:
                continue
            try:
                now = float(px.get(inst) or 0)
                base = float(w)
            except Exception:
                continue
            if now <= 0 or base <= 0:
                continue
            rets[inst] = now / base - 1.0
        with self._blag_lock:
            self._blag_pre = {
                "hour_ts": hour_ts,
                "src": src,
                "btc": btc_ret,
                "ret": rets,
            }
        hk, _ = _bj_hour_open_ms(datetime.fromtimestamp(hour_ts / 1000.0, tz=BJ))
        log.info(
            "BOARD blag prep hour=%s src=%s n=%d btc=%+.4f",
            hk,
            src,
            len(rets),
            btc_ret,
        )

    def _blag_pre_covers_now(self) -> bool:
        pre = self._blag_pre
        if not isinstance(pre, dict):
            return False
        want = int(getattr(self, "_blag_force_hour_ts", 0) or 0)
        if want <= 0:
            try:
                _, want = _bj_hour_open_ms()
            except Exception:
                return False
        return int(pre.get("hour_ts") or 0) == int(want) and pre.get("btc") is not None

    def _blag_cached_lead(self, inst: str, side: str, mins: int) -> float | None:
        """Lead from memory only: boundary ticker and the 4m close in ``_blag_lookback``.

        Does not read the 1m files. None if this hour's close is not in memory.
        """
        del mins
        inst_s = str(inst)
        with self._blag_lock:
            look = dict(self._blag_lookback or {})
            hour_ts = int(self._blag_hour_ts or 0)
            pre = dict(self._blag_pre) if isinstance(self._blag_pre, dict) else {}
        if hour_ts <= 0 or inst_s not in look:
            return None
        btc_id = "BTC-USDT-SWAP"
        try:
            base = float(look.get(inst_s) or 0)
            btc_base = float(look.get(btc_id) or 0)
        except Exception:
            return None
        if base <= 0 or btc_base <= 0:
            return None
        px, src = self._boundary_open_px(hour_ts)
        if src not in {"t59", "h00"}:
            if (
                int(pre.get("hour_ts") or 0) == hour_ts
                and inst_s in (pre.get("ret") or {})
            ):
                try:
                    ret = float((pre.get("ret") or {})[inst_s])
                    btc = float(pre.get("btc") or 0)
                except Exception:
                    return None
                if str(side).lower() == "long":
                    return ret - btc
                return btc - ret
            return None
        try:
            now = float(px.get(inst_s) or 0)
            btc_now = float(px.get(btc_id) or 0)
        except Exception:
            return None
        if now <= 0 or btc_now <= 0:
            return None
        ret = now / base - 1.0
        btc = btc_now / btc_base - 1.0
        if str(side).lower() == "long":
            return ret - btc
        return btc - ret

    def _btc_lead_nm(self, inst: str, side: str, mins: int) -> float | None:
        """Relative Nm lead vs BTC. >0 = with trade side vs BTC. None=unknown.

        Matches BT ``btc_lead_nm`` (closed 1m marks).
        """
        m = max(1, int(mins))
        now_ms = int(time.time() * 1000)
        win = m * 60_000
        px_now = float(self._1m_close_at_or_before(inst, now_ms) or 0.0)
        px_w = float(self._1m_close_at_or_before(inst, now_ms - win) or 0.0)
        b_now = float(self._1m_close_at_or_before("BTC-USDT-SWAP", now_ms) or 0.0)
        b_w = float(self._1m_close_at_or_before("BTC-USDT-SWAP", now_ms - win) or 0.0)
        if px_now <= 0 or px_w <= 0 or b_now <= 0 or b_w <= 0:
            return None
        ret = px_now / px_w - 1.0
        btc = b_now / b_w - 1.0
        if str(side).lower() == "long":
            return ret - btc
        return btc - ret

    def _entry_btc_lag_skip(
        self, inst: str, side: str, *, cache_only: bool = False
    ) -> bool:
        """BT try_enter blag: closed-1m lead vs BTC < -thr → 顺延. False=unknown/ok."""
        thr = max(0.0, float(getattr(self.cfg, "entry_btc_lag_skip", 0) or 0))
        if thr <= 0:
            return False
        if bool(getattr(self.cfg, "entry_btc_lag_long_only", False)) and str(
            side
        ).lower() != "long":
            return False
        mins = max(1, int(getattr(self.cfg, "entry_btc_lag_min", 5) or 5))
        # 4m close is the in-memory lookback. Do not fall through to disk 1m.
        del cache_only
        lead = self._blag_cached_lead(str(inst), side, mins)
        if lead is None:
            return False
        if float(lead) < -thr + 1e-15:
            log.info(
                "skip %s btc_lag side=%s lead=%.4f thr=%.4f %sm pre=%s (顺延)",
                inst,
                side,
                float(lead),
                thr,
                mins,
                "hour" if self._blag_pre_covers_now() else "live",
            )
            return True
        return False

    def _bj01_filter_side(self, side: str) -> str:
        """Side used for entry filters when ``bj01_invert_entry``.

        Jobs are already flipped for fill (A opens opposite of D). Blag / divx
        must still use D's side so the surviving coin set matches D.
        """
        s = "long" if str(side).lower() == "long" else "short"
        if bool(getattr(self.cfg, "bj01_invert_entry", False)):
            return "short" if s == "long" else "long"
        return s

    def _apply_bj01_invert_jobs(
        self, jobs: list[tuple[str, int, list]]
    ) -> list[tuple[str, int, list]]:
        """Flip fill side on a D-sided plan: D short X → this account long X."""
        if not bool(getattr(self.cfg, "bj01_invert_entry", False)):
            return list(jobs or [])
        by: dict[str, list] = {"long": [], "short": []}
        for side, _cap, picks in jobs or []:
            s0 = "long" if str(side).lower() == "long" else "short"
            s1 = "short" if s0 == "long" else "long"
            by[s1].extend(list(picks or []))
        out: list[tuple[str, int, list]] = []
        for s in ("long", "short"):
            rows = by[s]
            if not rows:
                continue
            n_side_now = sum(
                1
                for x in (self.state.open_legs or [])
                if isinstance(x, dict) and self._leg_side(x) == s
            )
            out.append((s, int(n_side_now + len(rows)), rows))
        n_long = sum(len(sp) for s, _c, sp in out if s == "long")
        n_short = sum(len(sp) for s, _c, sp in out if s == "short")
        if n_long >= n_short and n_long > 0:
            self.state.hedge_flow_side = "long"
        elif n_short > 0:
            self.state.hedge_flow_side = "short"
        return out

    def _blag_filter_pick_jobs(
        self,
        jobs: list[tuple[str, int, list]],
        *,
        d_sided_plan: bool = False,
    ) -> list[tuple[str, int, list]]:
        """Drop lagging names using the boundary ticker and the 4m 1m close already in hand.

        No extra 1m fetch. Missing lead keeps the name.

        ``d_sided_plan=True``: jobs are still D fill-sides (shared plan before
        per-account invert). Do not call ``_bj01_filter_side`` — that helper
        assumes jobs were already flipped for an invert account.
        """
        if not self._blag_on():
            return list(jobs or [])
        out: list[tuple[str, int, list]] = []
        skipped: list[str] = []
        kept_n = 0
        for side, cap, picks in jobs or []:
            rows = []
            if d_sided_plan:
                filt_side = "long" if str(side).lower() == "long" else "short"
            else:
                filt_side = self._bj01_filter_side(str(side))
            for row in picks or []:
                inst = str(row[0])
                if self._entry_btc_lag_skip(inst, filt_side, cache_only=True):
                    skipped.append(inst.split("-")[0])
                    continue
                rows.append(row)
            if rows:
                out.append((str(side), int(cap), rows))
                kept_n += len(rows)
        if skipped or jobs:
            pre = self._blag_pre if isinstance(self._blag_pre, dict) else {}
            log.info(
                "BOARD blag filter src=%s skip=%s kept=%d",
                pre.get("src") or "-",
                ",".join(skipped) or "-",
                kept_n,
            )
        return out

    @staticmethod
    def _leg_entry_ms(leg: dict[str, Any]) -> int:
        try:
            opened = float(leg.get("opened_ts") or 0)
        except Exception:
            opened = 0.0
        if opened <= 0:
            return 0
        return int(opened * 1000.0)

    @staticmethod
    def _1m_bar_ends_at_or_before_entry(rt: int, entry_ms: int) -> bool:
        """True when the 1m bar fully ended before/at fill — must not raise peak."""
        if entry_ms <= 0 or rt <= 0:
            return False
        return int(rt) + 60_000 <= int(entry_ms)

    def _prime_trail_1m_cursor(self, leg: dict[str, Any]) -> None:
        """Seed trail_1m_ts so pre-entry closed minutes are never peak-scanned.

        Live DOOD 2026-10-21: 00:00 fill used 23:59 high → peak=3.19% → floor
        above last → 51280 → phantom trail-through-floor in ~13s.
        """
        if int(leg.get("trail_1m_ts") or 0) > 0:
            return
        entry_ms = self._leg_entry_ms(leg)
        if entry_ms <= 0:
            return
        entry_minute = (entry_ms // 60_000) * 60_000
        leg["trail_1m_ts"] = int(entry_minute - 60_000)

    def _closed_1m_fav(
        self, inst: str, side: str, *, entry_ms: int = 0
    ) -> float:
        """Favorable extreme of the last closed 1m (long=high, short=low).

        When entry_ms is set, ignore bars that ended at/before the fill.
        """
        bar = self._closed_1m_bar(inst)
        if not bar:
            return 0.0
        rt, _o, h, l, c = bar
        if self._1m_bar_ends_at_or_before_entry(int(rt), int(entry_ms or 0)):
            return 0.0
        if str(side or "").lower() == "long":
            return float(h) if h > 0 else float(c)
        return float(l) if l > 0 else float(c)

    def _closed_1m_adv(
        self, inst: str, side: str, *, entry_ms: int = 0
    ) -> float:
        """Adverse extreme of the last closed 1m (long=low, short=high).

        When entry_ms is set, ignore bars that ended at/before the fill.
        """
        bar = self._closed_1m_bar(inst)
        if not bar:
            return 0.0
        rt, _o, h, l, c = bar
        if self._1m_bar_ends_at_or_before_entry(int(rt), int(entry_ms or 0)):
            return 0.0
        if str(side or "").lower() == "long":
            return float(l) if l > 0 else float(c)
        return float(h) if h > 0 else float(c)

    def _pending_protect_algos(
        self, inst_id: str, side: str
    ) -> list[dict[str, Any]]:
        side_s = "long" if str(side).lower() == "long" else "short"
        want = {side_s, "net", ""}
        out: list[dict[str, Any]] = []
        for ord_type in ("conditional", "oco", "trigger"):
            try:
                rows = (
                    self.client.get_orders_algo_pending(
                        inst_id=inst_id, ord_type=ord_type
                    ).get("data")
                    or []
                )
            except Exception as e:
                log.warning("algo-pending chase %s %s: %s", inst_id, ord_type, e)
                continue
            for a in rows:
                ps = str(a.get("posSide") or "").lower()
                if ps and ps not in want:
                    continue
                out.append(a)
        return out

    def _chase_protect_triggers_tick(self) -> None:
        """If TP algo not fired yet, pull trigger toward last to rest limit ASAP.

        SL trigger stays at true SL (chasing SL+limit would market-close early).
        OCO is converted to split conditionals first so arming TP does not cancel SL.
        """
        if self.cfg.dry_run or not self._chase_protect_on() or not self.state.open_legs:
            return
        seen: set[tuple[str, str]] = set()
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            key = (inst, side)
            if not inst or key in seen:
                continue
            seen.add(key)
            entry = float(leg.get("entry") or 0)
            true_tp = float(leg.get("tp") or 0)
            if true_tp <= 0 and entry > 0:
                true_tp = float(self._tp_px(entry, inst, side) or 0)
            # Sanity: chase must use real TP price, never an armed-near-entry trigger
            if entry > 0 and true_tp > 0:
                side_chk = "long" if str(side).lower() == "long" else "short"
                bad = (
                    true_tp <= entry
                    if side_chk == "long"
                    else true_tp >= entry
                )
                if bad:
                    fixed = float(self._tp_px(entry, inst, side) or 0)
                    log.warning(
                        "leg tp sanity %s %s entry=%s tp=%s 鈫?%s",
                        side,
                        inst,
                        entry,
                        true_tp,
                        fixed,
                    )
                    true_tp = fixed
                    try:
                        leg["tp"] = fixed
                    except Exception:
                        pass
            true_sl = float(leg.get("sl") or 0)
            if true_sl <= 0 and entry > 0:
                true_sl = float(self._sl_px(entry, inst, side) or 0)
            if true_tp <= 0:
                continue
            last = self._last_px_inst(inst)
            if last <= 0:
                continue
            algos = self._pending_protect_algos(inst, side)
            ocos = [
                a
                for a in algos
                if str(a.get("ordType") or "").lower() == "oco"
                or (
                    a.get("tpTriggerPx") not in (None, "", "0")
                    and a.get("slTriggerPx") not in (None, "", "0")
                )
            ]
            if ocos:
                # Split so TP arm cannot cancel SL
                exch = self._position_sz(inst, side)
                if exch < 0:
                    exch = float(leg.get("sz") or 0)
                if exch > 0 and true_sl > 0:
                    self._cancel_side_algos(inst, side)
                    self._place_split_protect(
                        inst,
                        entry,
                        exch,
                        sl_px=true_sl,
                        tp_px=true_tp,
                        side=side,
                        last=last,
                    )
                    log.info(
                        "chase split OCO鈫扵P+SL %s %s last=%s tp=%s sl=%s",
                        side,
                        inst,
                        last,
                        true_tp,
                        true_sl,
                    )
                continue

            tp_algos = [
                a
                for a in algos
                if a.get("tpTriggerPx") not in (None, "", "0")
                and a.get("slTriggerPx") in (None, "", "0")
            ]
            side_s = side
            past_tp = self._last_through_true_tp(last, true_tp, side_s)
            if not tp_algos:
                # TP algo already fired 鈫?resting limit, or missing protect
                if past_tp:
                    rest = self._side_tp_resting_limit_sz(inst, side_s)
                    if rest > 1e-9:
                        # Real TP limits still on book 鈥?wait for fill; do NOT
                        # market-flatten (chase used to wipe them when arm鈮坋ntry).
                        continue
                    # Through true TP and no resting limit 鈥?force flatten
                    try:
                        resp = self.client.get_orders_pending(
                            inst_type="SWAP", inst_id=inst
                        )
                        close_side = "sell" if side_s == "long" else "buy"
                        for o in resp.get("data") or []:
                            if str(o.get("side") or "").lower() != close_side:
                                continue
                            oid = str(o.get("ordId") or "")
                            if oid:
                                try:
                                    self.client.cancel_order(inst, ord_id=oid)
                                except Exception:
                                    pass
                    except Exception:
                        pass
                    try:
                        self._close_inst(inst, side=side_s)
                        log.info(
                            "chase TP past+stuck 鈫?market close %s %s last=%s tp=%s",
                            side_s,
                            inst,
                            last,
                            true_tp,
                        )
                    except Exception as e:
                        log.warning("chase TP force close %s: %s", inst, e)
                continue
            for a in tp_algos:
                aid = str(a.get("algoId") or "")
                if not aid:
                    continue
                try:
                    cur_trig = float(a.get("tpTriggerPx") or 0)
                except Exception:
                    cur_trig = 0.0
                if past_tp:
                    # Already through true TP but algo not done 鈥?force market exit
                    body = {
                        "instId": inst,
                        "algoId": aid,
                        "newTpTriggerPx": self._fmt_px(inst, last),
                        "newTpOrdPx": "-1",
                        "newTpTriggerPxType": "last",
                    }
                    try:
                        resp = self.client.amend_algo_order(body)
                        row = (resp.get("data") or [{}])[0]
                        log.info(
                            "chase TP past鈫抦arket %s %s last=%s true_tp=%s sCode=%s",
                            side,
                            inst,
                            last,
                            true_tp,
                            row.get("sCode"),
                        )
                    except Exception as e:
                        log.warning("chase TP market amend %s: %s", inst, e)
                    continue
                armed = self._armed_tp_trigger(
                    inst, last, true_tp, side_s, entry=float(entry)
                )
                # Pull trigger toward last (short: higher trig; long: lower trig)
                if side_s == "long":
                    better = armed < cur_trig - 1e-12 or cur_trig <= 0
                else:
                    better = armed > cur_trig + 1e-12 or cur_trig <= 0
                if not better:
                    continue
                # Keep each slice's distinct limit px (do not collapse to one level)
                cur_ord = str(a.get("tpOrdPx") or "").strip()
                if cur_ord and cur_ord not in {"-1", "0"}:
                    new_ord = cur_ord
                else:
                    new_ord = self._tp_protect_ord_px(inst, true_tp, side_s)
                body = {
                    "instId": inst,
                    "algoId": aid,
                    "newTpTriggerPx": self._fmt_px(inst, armed),
                    "newTpOrdPx": new_ord,
                    "newTpTriggerPxType": "last",
                }
                try:
                    resp = self.client.amend_algo_order(body)
                    row = (resp.get("data") or [{}])[0]
                    sc = str(row.get("sCode") or "0")
                    if sc != "0":
                        log.warning(
                            "chase TP amend %s sCode=%s %s",
                            inst,
                            sc,
                            row.get("sMsg") or row,
                        )
                    else:
                        log.info(
                            "chase TP trig %s %s %s鈫?s (true_tp=%s last=%s)",
                            side,
                            inst,
                            cur_trig,
                            armed,
                            true_tp,
                            last,
                        )
                except Exception as e:
                    log.warning("chase TP amend %s: %s", inst, e)

    def _place_short(self, inst_id: str, last: float, sz: float, session_key: str) -> Optional[LegState]:
        return self._place_entry(inst_id, last, sz, session_key, "short")

    def _place_long(self, inst_id: str, last: float, sz: float, session_key: str) -> Optional[LegState]:
        return self._place_entry(inst_id, last, sz, session_key, "long")

    def _place_entry(
        self, inst_id: str, last: float, sz: float, session_key: str, side: str
    ) -> Optional[LegState]:
        side_s = "long" if str(side).lower() == "long" else "short"
        open_side = "buy" if side_s == "long" else "sell"
        if self._sim_order_now():
            log.info(
                "SIM ORDER no-send account=%s side=%s inst=%s sz=%s last=%s",
                self.cfg.account_id or "default",
                side_s,
                inst_id,
                sz,
                last,
            )
            return None
        if not self.cfg.dry_run and not self._set_lever(inst_id, pos_side=side_s):
            log.error("skip place %s: set_lever failed", inst_id)
            self.state.last_error = f"set_lever failed {inst_id}"
            return None
        if self._inst_entry_blocked(inst_id):
            log.info("skip place %s: entry blocked (sl/trail cool)", inst_id)
            return None
        blocked, until = self._fills_ok_blocked()
        if blocked:
            log.info(
                "skip place %s: fill_ok_after until=%.0f (BT poll wait)",
                inst_id,
                until,
            )
            return None
        entry_px = float(last)
        sl_px = self._sl_px(entry_px, inst_id, side_s)
        tp_px = self._tp_px(entry_px, inst_id, side_s) or 0.0
        cid = self._new_cl_ord_id(
            f"{session_key.replace('-', '').replace('_', '')}"
            f"{'L' if side_s == 'long' else 'S'}"
            f"{inst_id.split('-')[0][:4]}"
        )
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.cfg.td_mode,
            "side": open_side,
            "ordType": "market",
            "sz": self._fmt_sz(inst_id, float(sz)),
            "clOrdId": cid,
        }
        attach = self._attach_protect(entry_px, inst_id, side_s)
        if attach:
            body["attachAlgoOrds"] = attach
        if self._pos_mode == "long_short_mode":
            body["posSide"] = side_s
        if self.cfg.dry_run:
            log.info(
                "[dry] %s %s sz=%s last=%s sl=%s tp=%s",
                side_s.upper(),
                inst_id,
                sz,
                entry_px,
                sl_px,
                tp_px or "-",
            )
            return LegState(
                inst_id,
                cid,
                entry_px,
                sl_px,
                sz,
                time.time(),
                session_key,
                tp=tp_px,
                side=side_s,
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
                            side=side_s,
                        )
                        if leg:
                            try:
                                self._reattach_sl_remaining(inst_id, side_s)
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
                        "attach TP/SL fail %s sCode=%s %s 鈥?place protective algo",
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
                        fill_sz = got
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
                            fill_sz = got
                except Exception as e:
                    log.info("order fill lookup %s: %s", inst_id, e)
            sl_px = self._sl_px(entry_px, inst_id, side_s)
            tp_px = self._tp_px(entry_px, inst_id, side_s) or 0.0
            slip = abs(entry_px - float(last)) / max(float(last), 1e-12)
            if attach_ok and slip > 0.001:
                # Attached protect used board last; re-arm at fill px
                log.info(
                    "fill slip %s last=%.6f fill=%.6f (%.2f%%) 鈥?reattach TP/SL@sl=%s tp=%s",
                    inst_id,
                    last,
                    entry_px,
                    slip * 100,
                    sl_px,
                    tp_px or "-",
                )
                try:
                    self._cancel_side_algos(inst_id, side_s)
                    self._cancel_side_close_limits(inst_id, side_s)
                except Exception:
                    pass
                attach_ok = False
            if not attach_ok:
                try:
                    if self._use_split_protect():
                        ok = self._place_split_protect(
                            inst_id,
                            entry_px,
                            float(fill_sz),
                            sl_px=sl_px,
                            tp_px=tp_px if tp_px > 0 else None,
                            side=side_s,
                            last=float(entry_px),
                        )
                        if not ok:
                            log.warning(
                                "protect retry once %s %s", side_s, inst_id
                            )
                            time.sleep(0.35)
                            self._cancel_side_algos(inst_id, side_s)
                            self._cancel_side_close_limits(inst_id, side_s)
                            ok = self._place_split_protect(
                                inst_id,
                                entry_px,
                                float(fill_sz),
                                sl_px=sl_px,
                                tp_px=tp_px if tp_px > 0 else None,
                                side=side_s,
                                last=float(entry_px),
                            )
                        if not ok:
                            log.error(
                                "protect STILL failed %s %s 鈥?naked until manual/max-hold",
                                side_s,
                                inst_id,
                            )
                    else:
                        body_sl = self._protective_algo_body(
                            inst_id,
                            entry_px,
                            float(fill_sz),
                            sl_px=sl_px,
                            tp_px=tp_px if tp_px > 0 else None,
                            side=side_s,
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
            elif self._use_split_protect():
                # No attach by design 鈥?resting TP limits + SL conditional
                try:
                    ok = self._place_split_protect(
                        inst_id,
                        entry_px,
                        float(fill_sz),
                        sl_px=sl_px,
                        tp_px=tp_px if tp_px > 0 else None,
                        side=side_s,
                        last=float(entry_px),
                    )
                    if not ok:
                        log.warning("protect retry once %s %s", side_s, inst_id)
                        time.sleep(0.35)
                        self._cancel_side_algos(inst_id, side_s)
                        self._cancel_side_close_limits(inst_id, side_s)
                        ok = self._place_split_protect(
                            inst_id,
                            entry_px,
                            float(fill_sz),
                            sl_px=sl_px,
                            tp_px=tp_px if tp_px > 0 else None,
                            side=side_s,
                            last=float(entry_px),
                        )
                    if not ok:
                        log.error(
                            "protect STILL failed %s %s 鈥?naked until manual/max-hold",
                            side_s,
                            inst_id,
                        )
                except Exception as e:
                    log.warning("split protect after entry %s: %s", inst_id, e)
            log.info(
                "%s %s sz=%s entry=%s (board=%s) sl=%s tp=%s cid=%s",
                side_s.upper(),
                inst_id,
                fill_sz,
                entry_px,
                last,
                sl_px,
                tp_px or "-",
                cid,
            )
            self._clear_tp_pullback(inst_id)
            return LegState(
                inst_id,
                cid,
                float(entry_px),
                sl_px,
                float(fill_sz),
                time.time(),
                session_key,
                tp=tp_px,
                side=side_s,
            )
        except Exception as e:
            log.error("place %s: %s -> reconcile by clOrdId", inst_id, e)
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
                    side=side_s,
                )
                if leg:
                    try:
                        self._reattach_sl_remaining(inst_id, side_s)
                    except Exception:
                        pass
                    return leg
            # Position may exist without order visible yet 鈥?grace via pending check next tick
            if self._position_sz(inst_id, side_s) > 0 or self._has_strategy_pending_order(inst_id):
                log.warning(
                    "place ambiguous %s: exchange exposure/pending 鈥?keep placeholder leg + protect",
                    inst_id,
                )
                sl_px = self._sl_px(float(last), inst_id, side_s)
                tp_px = self._tp_px(float(last), inst_id, side_s) or 0.0
                try:
                    if self._use_split_protect() and float(sl_px or 0) > 0:
                        self._place_split_protect(
                            inst_id,
                            float(last),
                            float(sz),
                            sl_px=float(sl_px),
                            tp_px=tp_px if tp_px > 0 else None,
                            side=side_s,
                            last=float(last),
                        )
                except Exception as e:
                    log.warning("protect on ambiguous place %s: %s", inst_id, e)
                return LegState(
                    inst_id,
                    cid,
                    float(last),
                    sl_px,
                    int(sz),
                    time.time(),
                    session_key,
                    tp=tp_px,
                    side=side_s,
                )
            return None

    def _inst_local_legs(
        self, inst_id: str, side: Optional[str] = None
    ) -> list[dict[str, Any]]:
        out = [x for x in self.state.open_legs if str(x.get("inst_id")) == inst_id]
        if side:
            want = "long" if str(side).lower() == "long" else "short"
            out = [x for x in out if self._leg_side(x) == want]
        return out

    def _cancel_short_algos(self, inst_id: str) -> int:
        return self._cancel_side_algos(inst_id, "short")

    def _cancel_side_algos(self, inst_id: str, side: str = "short") -> int:
        """Cancel pending conditional/OCO algos on inst for this posSide."""
        if self.cfg.dry_run:
            return 0
        side_s = "long" if str(side).lower() == "long" else "short"
        want = {side_s, "net", ""}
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
                if ps and ps not in want:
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
            log.info("canceled %s %s algos on %s", n, side_s, inst_id)
        return n

    def _short_sl_algo_cover_sz(self, inst_id: str) -> float:
        return self._side_sl_algo_cover_sz(inst_id, "short")

    def _side_tp_resting_limit_sz(self, inst_id: str, side: str = "short") -> float:
        """Reduce-only / close-side limits on book (TP already triggered from conditional)."""
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        total = 0.0
        try:
            resp = self.client.get_orders_pending(inst_type="SWAP", inst_id=inst_id)
        except Exception as e:
            log.warning("pending orders TP cover %s: %s", inst_id, e)
            return -1.0
        for o in resp.get("data") or []:
            if str(o.get("side") or "").lower() != close_side:
                continue
            ps = str(o.get("posSide") or "").lower()
            if ps and ps not in {side_s, "net", ""}:
                continue
            ro = str(o.get("reduceOnly") or "").lower()
            # Algo-spawned TP limits are reduceOnly; if flag missing, still count
            # matching close-side+posSide while we hold the leg.
            if ro in {"false", "0", "no"}:
                continue
            try:
                total += abs(float(o.get("sz") or o.get("accFillSz") or 0))
            except Exception:
                pass
        return total

    def _side_tp_resting_limit_n(self, inst_id: str, side: str = "short") -> int:
        """Count of resting reduce-only close-side limits (TP slices on book)."""
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        n = 0
        try:
            resp = self.client.get_orders_pending(inst_type="SWAP", inst_id=inst_id)
        except Exception as e:
            log.warning("pending orders TP count %s: %s", inst_id, e)
            return -1
        for o in resp.get("data") or []:
            if str(o.get("side") or "").lower() != close_side:
                continue
            ps = str(o.get("posSide") or "").lower()
            if ps and ps not in {side_s, "net", ""}:
                continue
            ro = str(o.get("reduceOnly") or "").lower()
            if ro in {"false", "0", "no"}:
                continue
            n += 1
        return n

    def _side_tp_limits_below_floor(
        self, inst_id: str, side: str, entry: float
    ) -> bool:
        """True if any resting TP limit (or pending tpOrdPx) has profit < floor."""
        entry_f = float(entry or 0.0)
        min_p = self._tp_limit_min_profit_pct()
        if entry_f <= 0 or min_p <= 0:
            return False
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        # One tick of slack: round(ceil) can sit 1 tick past mathematical floor
        tick = float(self._tick_sz(inst_id) or 0.0)
        slack = (tick / entry_f) if tick > 0 else 0.0

        def _thin(px: float) -> bool:
            if px <= 0:
                return False
            if side_s == "long":
                gap = (px - entry_f) / entry_f
            else:
                gap = (entry_f - px) / entry_f
            return gap + slack + 1e-12 < min_p

        try:
            resp = self.client.get_orders_pending(inst_type="SWAP", inst_id=inst_id)
            for o in resp.get("data") or []:
                if str(o.get("side") or "").lower() != close_side:
                    continue
                ps = str(o.get("posSide") or "").lower()
                if ps and ps not in {side_s, "net", ""}:
                    continue
                ro = str(o.get("reduceOnly") or "").lower()
                if ro in {"false", "0", "no"}:
                    continue
                try:
                    px = float(o.get("px") or 0)
                except Exception:
                    continue
                if _thin(px):
                    return True
        except Exception as e:
            log.warning("TP floor check pending %s: %s", inst_id, e)

        # Pending conditional TP child prices (not yet resting)
        for a in self._pending_protect_algos(inst_id, side_s):
            if a.get("tpTriggerPx") in (None, "", "0"):
                continue
            raw = str(a.get("tpOrdPx") or "").strip()
            if raw in {"", "-1", "0"}:
                continue
            try:
                px = float(raw)
            except Exception:
                continue
            if _thin(px):
                return True
        return False

    def _cancel_side_close_limits(self, inst_id: str, side: str = "short") -> int:
        """Cancel resting reduce-only close limits (fired TP children) before reattach."""
        if self.cfg.dry_run:
            return 0
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        n = 0
        try:
            resp = self.client.get_orders_pending(inst_type="SWAP", inst_id=inst_id)
        except Exception as e:
            log.warning("pending close-limit cancel %s: %s", inst_id, e)
            return 0
        for o in resp.get("data") or []:
            if str(o.get("side") or "").lower() != close_side:
                continue
            ps = str(o.get("posSide") or "").lower()
            if ps and ps not in {side_s, "net", ""}:
                continue
            ro = str(o.get("reduceOnly") or "").lower()
            if ro in {"false", "0", "no"}:
                continue
            oid = str(o.get("ordId") or "")
            if not oid:
                continue
            try:
                self.client.cancel_order(inst_id, ord_id=oid)
                n += 1
            except Exception as e:
                log.warning("cancel close-limit %s %s: %s", inst_id, oid, e)
        if n:
            log.info("canceled %s %s close limits on %s", n, side_s, inst_id)
        return n

    def _side_sl_algo_cover_sz(self, inst_id: str, side: str = "short") -> float:
        """Sum of pending protect algo sizes for side. -1 = lookup failed; 0 = none.

        Soft SL: no exchange SL algo 鈥?coverage is resting TP limits (or infinite if no TP).
        When tp_pct>0, need both TP and SL coverage (may be separate conditionals in chase mode).
        Resting reduce-only close limits count as TP after trigger has fired.
        """
        if self.cfg.dry_run:
            return 1e18
        side_s = "long" if str(side).lower() == "long" else "short"
        need_tp = float(self.cfg.tp_pct or 0.0) > 0
        if self._soft_sl_on():
            if not need_tp:
                return 1e18
            rest = self._side_tp_resting_limit_sz(inst_id, side_s)
            if rest < 0:
                return -1.0
            return float(rest)
        want = {side_s, "net", ""}
        looked = False
        any_fail = False
        sl_total = 0.0
        tp_total = 0.0
        found_sl = False
        found_tp = False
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
                if ps and ps not in want:
                    continue
                try:
                    sz_a = abs(float(a.get("sz") or a.get("actualSz") or 0))
                except Exception:
                    sz_a = 0.0
                has_sl = a.get("slTriggerPx") not in (None, "", "0")
                has_tp = a.get("tpTriggerPx") not in (None, "", "0")
                if has_sl:
                    found_sl = True
                    sl_total += sz_a
                if has_tp:
                    found_tp = True
                    tp_total += sz_a
        if any_fail or not looked:
            return -1.0
        if not found_sl:
            return 0.0
        if need_tp:
            # Partial slice TPs may already rest on book while others still pending
            rest = self._side_tp_resting_limit_sz(inst_id, side_s)
            if rest < 0:
                return -1.0
            if rest > 0:
                found_tp = True
                tp_total += rest
            if not found_tp:
                return 0.0
        if need_tp:
            cover = min(sl_total, tp_total) if tp_total > 0 else 0.0
        else:
            cover = sl_total
        if cover <= 0:
            return -1.0 if (found_sl and sl_total <= 0) else 0.0
        return cover

    def _soft_sl_market_tick(self) -> None:
        """When soft SL on: if last through SL, cancel TP limits and market-flatten."""
        if self.cfg.dry_run or not self._soft_sl_on() or not self.state.open_legs:
            return
        seen: set[tuple[str, str]] = set()
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            key = (inst, side)
            if not inst or key in seen:
                continue
            seen.add(key)
            entry = float(leg.get("entry") or 0)
            sl_px = float(leg.get("sl") or 0)
            if sl_px <= 0 and entry > 0:
                sl_px = float(self._sl_px(entry, inst, side) or 0)
            if sl_px <= 0:
                continue
            last = self._last_px_inst(inst)
            if last <= 0:
                continue
            if not self._last_through_sl(last, sl_px, side):
                continue
            log.warning(
                "soft SL 鈫?market flat %s %s last=%s sl=%s entry=%s",
                side,
                inst,
                last,
                sl_px,
                entry,
            )
            try:
                self._cancel_side_close_limits(inst, side)
            except Exception:
                pass
            try:
                self._cancel_side_algos(inst, side)
            except Exception:
                pass
            sk_before = {
                str(x.get("session_key") or "")
                for x in self.state.open_legs
                if str(x.get("inst_id") or "") == inst
                and self._leg_side(x) == side
                and str(x.get("session_key") or "")
            }
            legs_hit = [
                dict(x)
                for x in self.state.open_legs
                if str(x.get("inst_id") or "") == inst and self._leg_side(x) == side
            ]
            ok = self._emergency_flatten_inst(inst, side)
            if not ok:
                log.error(
                    "soft SL flatten failed %s %s 鈥?keep legs / will retry",
                    side,
                    inst,
                )
                try:
                    self._reattach_sl_remaining(inst, side)
                except Exception:
                    pass
                continue
            for lg in legs_hit:
                self._finalize_leg_closed(inst, lg, hit_sl=True)
            self.state.open_legs = [
                x
                for x in self.state.open_legs
                if not (str(x.get("inst_id") or "") == inst and self._leg_side(x) == side)
            ]
            for sk in sk_before:
                if sk and not any(
                    str(x.get("session_key") or "") == sk for x in self.state.open_legs
                ):
                    self._mark_session_done(sk)
            self._save_state()

    def _emergency_flatten_inst(self, inst_id: str, side: str = "short") -> bool:
        """Force-flat ALL size on inst+side. True only if exchange side is ~0."""
        if self.cfg.dry_run:
            return True
        side_s = "long" if str(side).lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        try:
            self._cancel_side_algos(inst_id, side_s)
        except Exception:
            pass
        try:
            self._cancel_side_close_limits(inst_id, side_s)
        except Exception:
            pass
        exch = self._position_sz(inst_id, side_s)
        if exch < 0:
            log.warning("emergency flatten %s %s: pos lookup failed", side_s, inst_id)
            return False
        if exch <= 1e-9:
            return True
        try:
            kwargs: dict[str, Any] = {"mgn_mode": self.cfg.td_mode, "auto_cancel": True}
            if self._pos_mode == "long_short_mode":
                kwargs["pos_side"] = side_s
            self.client.close_position(inst_id, **kwargs)
        except Exception as e:
            log.warning("emergency close_position %s %s: %s -> market reduce all", side_s, inst_id, e)
            try:
                body: dict[str, Any] = {
                    "instId": inst_id,
                    "tdMode": self.cfg.td_mode,
                    "side": close_side,
                    "ordType": "market",
                    "sz": self._fmt_sz(inst_id, float(exch)),
                    "reduceOnly": True,
                    "clOrdId": self._new_cl_ord_id("ef"),
                }
                if self._pos_mode == "long_short_mode":
                    body["posSide"] = side_s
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
        left = self._position_sz(inst_id, side_s)
        if left < 0:
            log.warning("emergency flatten %s %s: post lookup failed", side_s, inst_id)
            return False
        if left > 1e-9:
            log.error("emergency flatten %s %s still left=%.4f", side_s, inst_id, left)
            return False
        log.warning("emergency flatten OK %s %s", side_s, inst_id)
        return True

    def _ensure_open_legs_have_sl(self) -> None:
        """Re-hang SL if missing or algo sz cannot cover exchange size (per side)."""
        if self.cfg.dry_run or not self.state.open_legs:
            return
        seen: set[tuple[str, str]] = set()
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            key = (inst, side)
            if not inst or key in seen:
                continue
            seen.add(key)
            exch = self._position_sz(inst, side)
            if exch < 0:
                continue
            if exch <= 0:
                continue
            # Migrate legacy chase TP conditionals 鈫?resting limits (+ keep/place exchange SL)
            if not self._chase_protect_on() and float(self.cfg.tp_pct or 0.0) > 0:
                try:
                    pend = self._pending_protect_algos(inst, side)
                    tp_cond = [
                        a
                        for a in pend
                        if a.get("tpTriggerPx") not in (None, "", "0")
                        and a.get("slTriggerPx") in (None, "", "0")
                    ]
                    oco = [
                        a
                        for a in pend
                        if str(a.get("ordType") or "").lower() == "oco"
                        or (
                            a.get("tpTriggerPx") not in (None, "", "0")
                            and a.get("slTriggerPx") not in (None, "", "0")
                        )
                    ]
                    # Soft SL legacy only: also strip SL-only conditionals
                    sl_cond = []
                    if self._soft_sl_on():
                        sl_cond = [
                            a
                            for a in pend
                            if a.get("slTriggerPx") not in (None, "", "0")
                            and a.get("tpTriggerPx") in (None, "", "0")
                        ]
                    # Exchange SL with limit child 鈫?rebuild as market (-1)
                    sl_not_mkt = [
                        a
                        for a in pend
                        if a.get("slTriggerPx") not in (None, "", "0")
                        and str(a.get("slOrdPx") or "").strip() not in {"", "-1"}
                    ]
                    if tp_cond or oco or sl_cond or sl_not_mkt:
                        log.info(
                            "migrate protect鈫抣imitTP+mktSL %s %s (tp=%d oco=%d soft_sl=%d lim_sl=%d)",
                            side,
                            inst,
                            len(tp_cond),
                            len(oco),
                            len(sl_cond),
                            len(sl_not_mkt),
                        )
                        self._cancel_side_algos(inst, side)
                        self._cancel_side_close_limits(inst, side)
                        self._reattach_sl_remaining(inst, side)
                        continue
                except Exception as e:
                    log.warning("protect migrate %s %s: %s", side, inst, e)
            # Collapse multi-slice TP when cfg wants a single limit at tp%
            n_want = int(getattr(self.cfg, "tp_limit_split_n", 1) or 1)
            if n_want <= 1 and float(self.cfg.tp_pct or 0.0) > 0:
                try:
                    n_lim = self._side_tp_resting_limit_n(inst, side)
                    if n_lim > 1:
                        log.info(
                            "migrate TP ladder→single %s %s (resting=%d → split_n=1)",
                            side,
                            inst,
                            n_lim,
                        )
                        self._cancel_side_algos(inst, side)
                        self._cancel_side_close_limits(inst, side)
                        self._reattach_sl_remaining(inst, side)
                        continue
                except Exception as e:
                    log.warning("TP collapse %s %s: %s", side, inst, e)
            cover = self._side_sl_algo_cover_sz(inst, side)
            if cover < 0:
                # Unknown coverage: never cancel existing protection
                log.warning(
                    "open %s %s: algo cover lookup failed 鈥?keep existing SL",
                    side,
                    inst,
                )
                continue
            if cover + 1e-6 >= exch:
                # SL(+TP) coverage OK 鈥?do not re-judge TP limit prices each poll.
                # Floor/clamp applies only when placing; poll only repairs missing cover.
                continue
            log.warning(
                "open %s %s TP/SL cover=%.4f < exch=%.4f 鈥?cancel+reattach",
                side,
                inst,
                cover,
                exch,
            )
            self._cancel_side_algos(inst, side)
            self._cancel_side_close_limits(inst, side)
            self._reattach_sl_remaining(inst, side)
            new_cover = self._side_sl_algo_cover_sz(inst, side)
            if new_cover >= 0 and new_cover + 1e-6 >= exch:
                continue
            log.error(
                "SL reattach incomplete %s %s cover=%s exch=%.4f 鈥?emergency flatten",
                side,
                inst,
                new_cover,
                exch,
            )
            sk_before = {
                str(x.get("session_key") or "")
                for x in self.state.open_legs
                if str(x.get("inst_id") or "") == inst
                and self._leg_side(x) == side
                and str(x.get("session_key") or "")
            }
            legs_em = [
                dict(x)
                for x in self.state.open_legs
                if str(x.get("inst_id") or "") == inst and self._leg_side(x) == side
            ]
            ok = self._emergency_flatten_inst(inst, side)
            if not ok:
                log.error(
                    "emergency flatten failed %s %s 鈥?KEEP local legs (do not orphan)",
                    side,
                    inst,
                )
                try:
                    self._reattach_sl_remaining(inst, side)
                except Exception:
                    pass
                continue
            for lg in legs_em:
                self._handle_leg_closed(inst, lg)
            self.state.open_legs = [
                x
                for x in self.state.open_legs
                if not (str(x.get("inst_id") or "") == inst and self._leg_side(x) == side)
            ]
            for sk in sk_before:
                if sk and not any(
                    str(x.get("session_key") or "") == sk for x in self.state.open_legs
                ):
                    self._mark_session_done(sk)

    def _reattach_sl_remaining(self, inst_id: str, side: str = "short") -> None:
        """After sized flatten (or failed reduce), put TP+SL back on leftover size."""
        if self.cfg.dry_run:
            return
        side_s = "long" if str(side).lower() == "long" else "short"
        rem = self._inst_local_legs(inst_id, side_s)
        if not rem:
            return
        # Drop prior TP limits + SL algos so reattach does not double-cover
        try:
            self._cancel_side_close_limits(inst_id, side_s)
        except Exception:
            pass
        try:
            self._cancel_side_algos(inst_id, side_s)
        except Exception:
            pass
        exch = self._position_sz(inst_id, side_s)
        if exch < 0:
            exch = sum(float(x.get("sz") or 0) for x in rem)
            log.warning(
                "reattach TP/SL %s %s: pos lookup failed, fallback local_sz=%.4f",
                side_s,
                inst_id,
                exch,
            )
        if exch <= 0:
            return
        sls = [float(x.get("sl") or 0) for x in rem if float(x.get("sl") or 0) > 0]
        entry = float(rem[-1].get("entry") or 0)
        if side_s == "long":
            sl_px = max(sls) if sls else 0.0
        else:
            sl_px = min(sls) if sls else 0.0
        if sl_px <= 0 and entry > 0:
            sl_px = self._sl_px(entry, inst_id, side_s)
        if sl_px <= 0:
            return
        tps = [float(x.get("tp") or 0) for x in rem if float(x.get("tp") or 0) > 0]
        if side_s == "long":
            tp_px: Optional[float] = min(tps) if tps else None
        else:
            tp_px = max(tps) if tps else None
        if tp_px is None and entry > 0:
            tp_px = self._tp_px(entry, inst_id, side_s)
        if self._use_split_protect():
            last = self._last_px_inst(inst_id) or entry
            self._place_split_protect(
                inst_id,
                entry,
                exch,
                sl_px=sl_px,
                tp_px=tp_px,
                side=side_s,
                last=last,
            )
            return
        body = self._protective_algo_body(
            inst_id, entry, exch, sl_px=sl_px, tp_px=tp_px, side=side_s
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

    def _close_inst(
        self, inst_id: str, sz: Optional[float] = None, side: Optional[str] = None
    ) -> bool:
        """Close exposure on one side.

        Prefer size-reduce when ``sz`` is set 鈥?H00/H01 often share the same
        inst; OKX ``close-position`` would wipe *both* hours' size.
        Never call close-position while other local legs share inst+side.
        If algos were canceled and reduce fails, reattach SL before returning.
        Position lookup failure (-1) is NOT treated as flat.
        """
        side_s = "long" if str(side or "short").lower() == "long" else "short"
        close_side = "sell" if side_s == "long" else "buy"
        if self.cfg.dry_run:
            log.info("[dry] close %s %s sz=%s", side_s, inst_id, sz)
            return True

        siblings = len(self._inst_local_legs(inst_id, side_s))
        has_sibling = siblings > 1
        canceled = False

        def _ensure_cancel() -> None:
            nonlocal canceled
            if not canceled:
                self._cancel_side_algos(inst_id, side_s)
                canceled = True

        def _restore_sl_if_needed() -> None:
            # Restore for ANY canceled path that failed (sole or sibling)
            if not canceled:
                return
            try:
                self._reattach_sl_remaining(inst_id, side_s)
            except Exception as e:
                log.error("restore SL after failed close %s %s: %s", side_s, inst_id, e)

        def _reduce(use_sz: float) -> bool:
            body: dict[str, Any] = {
                "instId": inst_id,
                "tdMode": self.cfg.td_mode,
                "side": close_side,
                "ordType": "market",
                "sz": self._fmt_sz(inst_id, float(use_sz)),
                "reduceOnly": True,
                "clOrdId": self._new_cl_ord_id("rd"),
            }
            if self._pos_mode == "long_short_mode":
                body["posSide"] = side_s
            resp = self.client.place_order(body)
            row = (resp.get("data") or [{}])[0]
            sc = str(row.get("sCode") or "0")
            if sc != "0":
                raise RuntimeError(f"sCode={sc} {row.get('sMsg') or row}")
            log.info("reduce %s %s sz=%s", side_s.upper(), inst_id, use_sz)
            return True

        def _pos_sz() -> float:
            """Exchange size for this side; -1 = lookup failed (do not treat as flat)."""
            return self._position_sz(inst_id, side_s)

        want = float(sz) if sz is not None and float(sz) > 0 else 0.0

        # Sibling hours share inst 鈫?sized reduce only; never close-position
        if has_sibling:
            if want <= 0:
                exch = _pos_sz()
                if exch < 0:
                    log.warning("sibling close %s: pos lookup failed -> abort", inst_id)
                    return False
                if exch == 0:
                    return True
                want = exch / float(siblings)
                log.warning(
                    "sibling close %s missing sz 鈥?infer %.4f (=exch/%s)",
                    inst_id,
                    want,
                    siblings,
                )
            if want <= 0:
                log.error("refuse close %s -> sibling legs, no usable sz", inst_id)
                return False
            try:
                _ensure_cancel()
                _reduce(want)
                return True
            except Exception as e:
                log.warning("sized close %s sz=%s: %s -> retry clipped", inst_id, want, e)
                try:
                    close_sz = _pos_sz()
                    if close_sz < 0:
                        log.warning(
                            "sized close retry %s: pos lookup failed -> restore SL",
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

        # Sole local leg 鈥?sized reduce when want>0 must NOT fall through to
        # close_position (excess cleanup leaves strategy size on purpose).
        if want > 0:
            try:
                _ensure_cancel()
                _reduce(want)
                left = _pos_sz()
                if left < 0:
                    log.warning(
                        "sole reduce %s: pos lookup failed after cancel 鈥?restore SL, abort",
                        inst_id,
                    )
                    _restore_sl_if_needed()
                    return False
                # Success even if residual remains (caller may reattach SL)
                return True
            except Exception as e:
                log.warning("sized close %s sz=%s: %s -> retry clipped", inst_id, want, e)
                try:
                    close_sz = _pos_sz()
                    if close_sz < 0:
                        log.warning(
                            "sized close retry %s: pos lookup failed -> restore SL",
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
                kwargs["pos_side"] = side_s
            self.client.close_position(inst_id, **kwargs)
            left_c = _pos_sz()
            if left_c < 0:
                log.warning(
                    "close_position %s: ok but pos lookup failed -> restore SL, abort",
                    inst_id,
                )
                _restore_sl_if_needed()
                return False
            if left_c > 1e-9:
                log.warning(
                    "close_position %s still left=%.4f 鈥?try market reduce",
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
            log.warning("close_position %s: %s -> try market buy", inst_id, e)
            try:
                close_sz = _pos_sz()
                if close_sz < 0:
                    log.warning("force close %s: pos lookup failed -> restore SL", inst_id)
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
                        "force reduce %s: pos lookup failed -> restore SL",
                        inst_id,
                    )
                    _restore_sl_if_needed()
                    return False
                if left2 > 1e-9:
                    log.warning("force reduce %s still left=%.4f 鈥?restore SL", inst_id, left2)
                    _restore_sl_if_needed()
                    return False
                return True
            except Exception as e2:
                log.error("force close %s: %s", inst_id, e2)
                _restore_sl_if_needed()
                return False

    @staticmethod
    def _hour_suffix(session_key: str) -> str:
        """'2026-08-09_h00' 鈫?'_h00'."""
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

    def _bj_next_midnight_ts(self, ts: float) -> float:
        dt = datetime.fromtimestamp(float(ts), tz=BJ)
        day0 = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return (day0 + timedelta(days=1)).timestamp()

    def _mark_sl_inst_cool(self, inst_id: str, *, now: Optional[float] = None) -> None:
        if not bool(self.cfg.sl_inst_cool_enabled):
            return
        bj_day = bool(getattr(self.cfg, "sl_cool_bj_day", False))
        sec = float(self.cfg.sl_inst_cool_sec or 0)
        if not bj_day and sec <= 0:
            return
        inst = str(inst_id or "")
        if not inst:
            return
        wall = time.time()
        anchor = 0.0
        if now is not None:
            try:
                anchor = float(now)
            except Exception:
                anchor = 0.0
        if bj_day:
            # Ledger: cool until the next BJ midnight of the fill, then the
            # day-roll wipe clears it. A late classify must not extend into
            # the new day.
            base = anchor if anchor > 0 else wall
            until = self._bj_next_midnight_ts(base)
            span = max(0.0, until - base)
        else:
            # Anchor may be fill time in the past (late classify). Never shrink
            # a fixed-length cool to already-expired; at least `sec` from wall.
            if anchor > 0:
                base = max(wall, anchor)
            else:
                base = wall
            until = base + sec
            span = sec
        prev = float((self.state.sl_inst_cool_until or {}).get(inst) or 0)
        self.state.sl_inst_cool_until[inst] = max(prev, until)
        log.info(
            "SL inst cool %s until=%.0f (%.0fs from base=%.0f bj_day=%s)",
            inst,
            until,
            span,
            base,
            bj_day,
        )

    def _inst_in_sl_cool(self, inst_id: str, *, now: Optional[float] = None) -> bool:
        # Honor until map even when SL-cool arming is off (div_cool writes here).
        self._prune_sl_inst_cool(now)
        until = float((self.state.sl_inst_cool_until or {}).get(str(inst_id) or "") or 0)
        if until <= 0:
            return False
        now_ts = float(now if now is not None else time.time())
        return until > now_ts

    def _mark_div_cool(self, inst_id: str) -> None:
        """BT parity: after div_exit, arm same-inst cool for div_cool_h via sl_cool_until."""
        sec = float(getattr(self.cfg, "div_cool_h", 0) or 0) * 3600.0
        if sec <= 0:
            return
        inst = str(inst_id or "")
        if not inst:
            return
        until = time.time() + sec
        prev = float((self.state.sl_inst_cool_until or {}).get(inst) or 0)
        self.state.sl_inst_cool_until[inst] = max(prev, until)
        log.info("div cool %s until=%.0f (%.0fs)", inst, until, sec)

    def _leg_pending_key(self, leg: dict[str, Any]) -> str:
        inst = str(leg.get("inst_id") or "")
        cid = str(leg.get("cl_ord_id") or "").strip()
        if inst and cid:
            return f"{inst}|{cid}"
        sess = str(leg.get("session_key") or "")
        ts = leg.get("opened_ts") or 0
        return f"{inst}|{sess}|{ts}" if inst else ""

    def _inst_close_resolve_pending(self, inst_id: str) -> bool:
        return False

    def _pop_close_resolve_pending(self, leg: dict[str, Any]) -> None:
        pending = self.state.close_resolve_pending
        pk = self._leg_pending_key(leg)
        if pk:
            pending.pop(pk, None)
        inst = str(leg.get("inst_id") or "")
        if inst:
            pending.pop(inst, None)

    def _inst_entry_blocked(self, inst_id: str, *, now: Optional[float] = None) -> bool:
        if self._inst_in_sl_cool(inst_id, now=now):
            return True
        return self._inst_in_trail_cool(inst_id, now=now)

    def _mark_tp_pullback(
        self, inst_id: str, exit_px: float, side: str = "short"
    ) -> None:
        pct = float(getattr(self.cfg, "tp_pullback_pct", 0) or 0)
        if pct <= 0 or float(exit_px) <= 0:
            return
        inst = str(inst_id or "")
        if not inst:
            return
        side_s = "long" if str(side).lower() == "long" else "short"
        self.state.tp_pullback_anchor[inst] = {
            "px": float(exit_px),
            "side": side_s,
            "ts": time.time(),
        }
        log.info(
            "TP pullback arm %s %s exit=%.8g need=%.2f%%",
            side_s,
            inst,
            float(exit_px),
            pct * 100.0,
        )

    def _clear_tp_pullback(self, inst_id: str) -> None:
        inst = str(inst_id or "")
        if inst and inst in (self.state.tp_pullback_anchor or {}):
            self.state.tp_pullback_anchor.pop(inst, None)

    def _tp_pullback_blocks(self, inst_id: str, last: float) -> bool:
        pct = float(getattr(self.cfg, "tp_pullback_pct", 0) or 0)
        if pct <= 0 or float(last) <= 0:
            return False
        raw = (self.state.tp_pullback_anchor or {}).get(str(inst_id) or "")
        if not isinstance(raw, dict):
            return False
        try:
            ap = float(raw.get("px") or 0)
        except Exception:
            return False
        if ap <= 0:
            return False
        side_s = "long" if str(raw.get("side") or "short").lower() == "long" else "short"
        if side_s == "long":
            return float(last) > ap * (1.0 - pct) + 1e-12
        return float(last) < ap * (1.0 + pct) - 1e-12

    def _resolve_final_hit_sl(self, leg: dict[str, Any]) -> tuple[bool, str]:
        """Final SL/TP after algo/fills/price; conservative SL if still unknown."""
        verdict, src = self._leg_exit_verdict(leg, include_price=True)
        if verdict is True:
            return True, src
        if verdict is False:
            return False, src
        inst = str(leg.get("inst_id") or "")
        log.warning("exit inconclusive -> conservative SL inst=%s", inst)
        return True, "conservative"

    def _classify_and_finalize(self, inst_s: str, leg: dict[str, Any]) -> None:
        if leg.get("_closed_finalized"):
            return
        verdict, src = self._leg_exit_verdict(leg, include_price=True)
        if verdict is True:
            log.info("close resolve %s -> SL (%s)", inst_s, src)
            self._finalize_leg_closed(inst_s, leg, hit_sl=True)
            return
        if verdict is False:
            log.info("close resolve %s -> TP (%s)", inst_s, src)
            self._finalize_leg_closed(inst_s, leg, hit_sl=False)
            return
        hit_sl, fin_src = self._resolve_final_hit_sl(leg)
        log.warning(
            "close resolve %s -> %s (%s)",
            inst_s,
            "SL" if hit_sl else "TP",
            fin_src,
        )
        self._finalize_leg_closed(inst_s, leg, hit_sl=hit_sl)

    def _finalize_leg_closed(
        self, inst_id: str, leg: dict[str, Any], *, hit_sl: bool
    ) -> None:
        if leg.get("_closed_finalized"):
            return
        leg["_closed_finalized"] = True
        inst = str(leg.get("inst_id") or "")
        if not inst:
            raw = str(inst_id or "")
            inst = raw.split("|", 1)[0] if raw else ""
        if inst:
            self._pop_close_resolve_pending(leg)
        # BT: trail exit ≠ hard SL for past5 / daily_sl / consec
        is_trail = bool(hit_sl and leg.get("trail_armed") and self._trail_on())
        session_key = str(leg.get("session_key") or "")
        self._track_mark(session_key, inst, hit_sl=bool(hit_sl and not is_trail))
        self._note_closed_leg_outcome(inst, leg, hit_sl=hit_sl, is_trail=is_trail)
        self._mark_fills_ok_after()

    def _handle_leg_closed(self, inst: str, leg: dict[str, Any]) -> None:
        """Classify exit immediately (algo 鈫?fills 鈫?price 鈫?conservative SL)."""
        if leg.get("_closed_finalized"):
            return
        inst_s, _, _, _ = self._leg_sl_prices(leg)
        if not inst_s:
            inst_s = str(inst or leg.get("inst_id") or "")
        self._classify_and_finalize(inst_s, leg)

    def _process_close_resolve_pending(self) -> None:
        """Drain legacy pending from older builds (retry before conservative SL)."""
        pending = dict(self.state.close_resolve_pending or {})
        if not pending:
            return
        kept: dict[str, Any] = {}
        for pk, row in pending.items():
            leg = dict(row.get("leg") or {})
            if not leg:
                log.warning("close resolve drop corrupt pending %s", pk)
                continue
            if leg.get("_closed_finalized"):
                continue
            inst_s = str(leg.get("inst_id") or str(pk).split("|", 1)[0])
            attempts = int(row.get("attempts") or 0) + 1
            include_price = attempts >= _CLOSE_RESOLVE_MAX_ATTEMPTS
            verdict, src = self._leg_exit_verdict(leg, include_price=include_price)
            if verdict is True:
                log.info(
                    "close resolve legacy %s -> SL (%s, try %d)", inst_s, src, attempts
                )
                self._classify_and_finalize(inst_s, leg)
                continue
            if verdict is False:
                log.info(
                    "close resolve legacy %s -> TP (%s, try %d)", inst_s, src, attempts
                )
                self._classify_and_finalize(inst_s, leg)
                continue
            if attempts >= _CLOSE_RESOLVE_MAX_ATTEMPTS:
                log.info(
                    "close resolve legacy %s conservative after %d tries",
                    inst_s,
                    attempts,
                )
                self._classify_and_finalize(inst_s, leg)
                continue
            row["attempts"] = attempts
            kept[pk] = row
            log.info(
                "close resolve legacy %s awaiting try %d/%d",
                inst_s,
                attempts,
                _CLOSE_RESOLVE_MAX_ATTEMPTS,
            )
        self.state.close_resolve_pending = kept

    def _note_closed_leg_sl(self, inst_id: str, hit_sl: bool) -> None:
        """Legacy hook 鈥?prefer _note_closed_leg_outcome with leg dict."""
        if hit_sl:
            self._mark_sl_inst_cool(inst_id)

    def _leg_closed_was_tp(self, leg: dict[str, Any]) -> bool:
        verdict, _src = self._leg_exit_verdict(leg, include_price=True)
        return verdict is False

    def _prune_consec_sl_cool(self, now: Optional[float] = None) -> None:
        now_ts = float(now if now is not None else time.time())
        until = float(self.state.consec_sl_cool_until or 0)
        if until > 0 and until <= now_ts:
            self.state.consec_sl_cool_until = 0.0

    def _consec_cool_blocked(self, now: Optional[float] = None) -> tuple[bool, float]:
        if not bool(self.cfg.consec_sl_enabled):
            return False, 0.0
        self._prune_consec_sl_cool(now)
        until = float(self.state.consec_sl_cool_until or 0)
        now_ts = float(now if now is not None else time.time())
        if until <= now_ts:
            return False, 0.0
        return True, until

    def _on_consec_sl_exit(self, *, dedupe_key: str = "", side: str = "") -> None:
        if not bool(self.cfg.consec_sl_enabled):
            return
        key = str(dedupe_key or "").strip()
        if key:
            seen: set[str] = getattr(self, "_consec_sl_tick_keys", set())
            if key in seen:
                return
            seen.add(key)
            self._consec_sl_tick_keys = seen
        cap = max(1, int(self.cfg.consec_sl_cap or 3))
        self.state.consec_sl_streak = int(self.state.consec_sl_streak or 0) + 1
        if self.state.consec_sl_streak < cap:
            log.info(
                "consec SL streak=%d/%d (TP resets)",
                self.state.consec_sl_streak,
                cap,
            )
            return
        sec = float(self.cfg.consec_sl_cool_sec or 0)
        if sec <= 0:
            self.state.consec_sl_streak = 0
            return
        now_ts = time.time()
        until = now_ts + sec
        prev = float(self.state.consec_sl_cool_until or 0)
        self.state.consec_sl_cool_until = max(prev, until)
        self.state.consec_sl_streak = 0
        log.warning(
            "CONSEC SL cap=%d -> no entries %.0fs (until=%.0f) flat=%s open=%d",
            cap,
            sec,
            self.state.consec_sl_cool_until,
            bool(self.cfg.consec_sl_flat),
            len(self.state.open_legs or []),
        )
        side_s = str(side or "").lower()
        if side_s in ("long", "short"):
            self._consec_flat_side = side_s
        if (
            bool(self.cfg.consec_sl_flat)
            and side_s in ("long", "short")
            and self.state.open_legs
        ):
            if self._in_pos_sync:
                self._deferred_consec_flat = True
                self._deferred_consec_side = side_s
            else:
                self._flatten_day_sl_losers(side_s, "consec_flat")

    def _mark_fills_ok_after(self, hit_ts: float | None = None) -> None:
        """BT parity: after any exit, wait entry_refill_wait_sec before new entries.

        entry_refill_wait_sec=None → legacy (=poll_sec). 0 → off (no gate).
        """
        wait = getattr(self.cfg, "entry_refill_wait_sec", None)
        if wait is None:
            delay = max(0.0, float(self.cfg.poll_sec or 30.0))
        else:
            delay = max(0.0, float(wait))
        if delay <= 0:
            return
        t = float(hit_ts if hit_ts is not None else time.time())
        until = t + delay
        prev = float(self.state.fills_ok_after or 0)
        self.state.fills_ok_after = max(prev, until)

    def _fills_ok_blocked(self, now_ts: float | None = None) -> tuple[bool, float]:
        wait = getattr(self.cfg, "entry_refill_wait_sec", None)
        if wait is not None and float(wait) <= 0:
            return False, 0.0
        until = float(self.state.fills_ok_after or 0)
        if until <= 0:
            return False, 0.0
        now = float(now_ts if now_ts is not None else time.time())
        if now < until:
            return True, until
        return False, until

    def _note_closed_leg_outcome(
        self,
        inst_id: str,
        leg: dict[str, Any],
        *,
        hit_sl: bool,
        is_trail: bool | None = None,
    ) -> None:
        if leg.get("_outcome_recorded"):
            return
        leg["_outcome_recorded"] = True
        inst = str(inst_id or leg.get("inst_id") or "")
        trail = (
            bool(is_trail)
            if is_trail is not None
            else bool(hit_sl and leg.get("trail_armed") and self._trail_on())
        )
        # BT reason=="trail": trail cool only; reset consec; do NOT day_sl / sl_inst_cool
        if trail:
            self._mark_trail_cool(inst)
            self._clear_tp_pullback(inst)
            self.state.consec_sl_streak = 0
            log.info(
                "trail exit (BT parity) inst=%s: skip daily_sl/consec/sl_inst_cool",
                inst,
            )
            return
        sl_anchor: Optional[float] = None
        if hit_sl and bool(self.cfg.sl_inst_cool_enabled):
            sl_anchor = self._leg_close_sl_fill_ts(leg)
            self._mark_sl_inst_cool(inst, now=sl_anchor)
            # SL wins — drop any mistaken TP pullback arm
            self._clear_tp_pullback(inst)
        if hit_sl:
            if sl_anchor is None:
                sl_anchor = self._leg_close_sl_fill_ts(leg)
            self._mark_bj01_h0_long_div(leg, reason="sl", hit_ts=sl_anchor)
            self._mark_bj01_next_hour_long_cool(leg, reason="sl", hit_ts=sl_anchor)
            self.state.day_sl_count = int(self.state.day_sl_count or 0) + 1
            if bool(getattr(self.cfg, "sl_sibling_flat", False)):
                self._flatten_day_sl_losers(self._leg_side(leg), reason="sl_sibling")
            if bool(getattr(self.cfg, "wave_probe", False)):
                side_w = self._leg_side(leg)
                self.state.wave_probe_block_hour[side_w] = int(time.time()) // 3600
            cap = int(getattr(self.cfg, "daily_sl_cap", 0) or 0)
            if (
                bool(getattr(self.cfg, "daily_sl_flat", False))
                and cap > 0
                and int(self.state.day_sl_count) == cap
            ):
                self._flatten_day_sl_losers(self._leg_side(leg))
            self._on_consec_sl_exit(dedupe_key=inst, side=self._leg_side(leg))
            if (
                bool(getattr(self.cfg, "short_sl_board_cool_bj_day", False))
                and self._leg_side(leg) == "short"
            ):
                day = datetime.now(BJ).strftime("%Y-%m-%d")
                self.state.short_sl_board_cool_day = day
                log.warning("short_sl_board_cool armed day=%s inst=%s", day, inst)
        else:
            self.state.consec_sl_streak = 0
            log.info("consec SL streak reset (TP) inst=%s", inst)
            # Arm same-inst reentry pullback from TP exit
            side_s = self._leg_side(leg)
            exit_px = 0.0
            for key in ("exit_px", "close_px", "avg_px", "tp"):
                try:
                    v = float(leg.get(key) or 0)
                except Exception:
                    v = 0.0
                if v > 0:
                    exit_px = v
                    break
            if exit_px <= 0:
                try:
                    entry = float(leg.get("entry") or 0)
                    tp_pct = float(self.cfg.tp_pct or 0)
                    if entry > 0 and tp_pct > 0:
                        exit_px = (
                            entry * (1.0 + tp_pct)
                            if side_s == "long"
                            else entry * (1.0 - tp_pct)
                        )
                except Exception:
                    exit_px = 0.0
            if exit_px > 0:
                self._mark_tp_pullback(inst, exit_px, side_s)

    def _short_position_sz(self, inst_id: str) -> float:
        return self._position_sz(inst_id, "short")

    def _position_sz(self, inst_id: str, side: str = "short") -> float:
        """Size on exchange for this inst+side (0 if flat). -1 if lookup failed.

        Classify by ``posSide`` first so a transient wrong ``_pos_mode`` cannot
        treat hedge shorts (pos>0, posSide=short) as flat.
        """
        side_s = "long" if str(side).lower() == "long" else "short"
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
            if ps == side_s:
                total += abs(raw)
            elif ps in {"long", "short"}:
                continue
            elif side_s == "short" and raw < 0:
                total += abs(raw)
            elif side_s == "long" and raw > 0:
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
        side: str = "short",
    ) -> bool:
        """Did price SL fire since open (short: 1H high>=sl; long: 1H low<=sl)?"""
        if entry <= 0 or sl_px <= 0:
            return False
        try:
            rows = ensure_candles(
                inst_id, "1H", limit=48, refresh_tip=bool(refresh_tip)
            )
        except Exception:
            return False
        since_ms = int(float(opened_ts) // 3600 * 3600 * 1000)  # entry hour bucket, not prior hour
        long_side = str(side).lower() == "long"
        for row in rows:
            try:
                ts = int(row[0])
                hi = float(row[2])
                lo = float(row[3])
            except Exception:
                continue
            if ts < since_ms:
                continue
            if long_side:
                if lo <= sl_px:
                    return True
            elif hi >= sl_px:
                return True
        return False

    def _leg_sl_prices(
        self, leg: dict[str, Any]
    ) -> tuple[str, float, float, float]:
        inst = str(leg.get("inst_id") or "")
        entry = float(leg.get("entry") or 0)
        sl_px = float(leg.get("sl") or 0)
        if sl_px <= 0 and entry > 0:
            side = self._leg_side(leg)
            if side == "long":
                sl_px = entry * (1.0 - float(self.cfg.sl_pct))
            else:
                sl_px = entry * (1.0 + float(self.cfg.sl_pct))
        opened_ts = float(leg.get("opened_ts") or 0)
        return inst, entry, sl_px, opened_ts

    def _leg_tp_px(self, leg: dict[str, Any]) -> float:
        tp = float(leg.get("tp") or 0)
        if tp <= 0:
            entry = float(leg.get("entry") or 0)
            if entry > 0:
                if self._leg_side(leg) == "long":
                    tp = entry * (1.0 + float(self.cfg.tp_pct or 0))
                else:
                    tp = entry * (1.0 - float(self.cfg.tp_pct or 0))
        return tp

    def _leg_algo_exit_verdict(
        self, inst_id: str, opened_ts: float, side: str = "short"
    ) -> Optional[bool]:
        """SL/TP from triggered OCO/conditional algos (actualSide tp|sl)."""
        if not inst_id or opened_ts <= 0:
            return None
        side_s = "long" if str(side).lower() == "long" else "short"
        want_ps = {side_s, "net", ""}
        try:
            resp = self.client.get_orders_algo_history(
                inst_type="SWAP",
                inst_id=inst_id,
                state="effective",
                ord_type="conditional,oco",
                limit=100,
            )
        except Exception as e:
            log.warning("algo-history exit %s: %s", inst_id, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        best_sl_ms: Optional[int] = None
        best_tp_ms: Optional[int] = None
        for a in resp.get("data") or []:
            try:
                if str(a.get("instId") or "") != inst_id:
                    continue
                ps = str(a.get("posSide") or "").lower()
                if ps and ps not in want_ps:
                    continue
                t = int(a.get("triggerTime") or 0)
                if t < opened_ms:
                    continue
                side_x = str(a.get("actualSide") or "").lower()
                if side_x == "sl":
                    best_sl_ms = t if best_sl_ms is None else min(best_sl_ms, t)
                elif side_x == "tp":
                    best_tp_ms = t if best_tp_ms is None else min(best_tp_ms, t)
            except Exception:
                continue
        if best_sl_ms is not None and best_tp_ms is not None:
            # Chase/split: TP conditional often goes effective early (arm limit on book)
            # before price ever hits true TP. If SL also fired, the exit is SL.
            if self._chase_protect_on() or self._use_split_protect():
                return True
            return best_sl_ms <= best_tp_ms
        if best_sl_ms is not None:
            return True
        if best_tp_ms is not None:
            return False
        return None

    def _leg_algo_sl_trigger_ms(
        self, inst_id: str, opened_ts: float, side: str = "short"
    ) -> Optional[int]:
        if not inst_id or opened_ts <= 0:
            return None
        side_s = "long" if str(side).lower() == "long" else "short"
        want_ps = {side_s, "net", ""}
        try:
            resp = self.client.get_orders_algo_history(
                inst_type="SWAP",
                inst_id=inst_id,
                state="effective",
                ord_type="conditional,oco",
                limit=100,
            )
        except Exception:
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        best: Optional[int] = None
        for a in resp.get("data") or []:
            try:
                if str(a.get("instId") or "") != inst_id:
                    continue
                ps = str(a.get("posSide") or "").lower()
                if ps and ps not in want_ps:
                    continue
                if str(a.get("actualSide") or "").lower() != "sl":
                    continue
                t = int(a.get("triggerTime") or 0)
                if t < opened_ms:
                    continue
                best = t if best is None else min(best, t)
            except Exception:
                continue
        return best

    def _leg_close_avg_px_from_fills(
        self, inst_id: str, opened_ts: float, *, side: str = "short"
    ) -> Optional[float]:
        if not inst_id or opened_ts <= 0:
            return None
        close_side = "sell" if str(side).lower() == "long" else "buy"
        try:
            resp = self.client.get_fills(inst_type="SWAP", inst_id=inst_id, limit=50)
        except Exception as e:
            log.warning("fills for close px %s: %s", inst_id, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        notional = 0.0
        total_sz = 0.0
        for f in resp.get("data") or []:
            try:
                if str(f.get("instId") or "") != inst_id:
                    continue
                if str(f.get("side") or "").lower() != close_side:
                    continue
                t = int(f.get("fillTime") or f.get("ts") or 0)
                if t < opened_ms:
                    continue
                px = float(f.get("fillPx") or 0)
                sz = float(f.get("fillSz") or 0)
                if px <= 0 or sz <= 0:
                    continue
                notional += px * sz
                total_sz += sz
            except Exception:
                continue
        if total_sz <= 0:
            return None
        return notional / total_sz

    def _leg_close_avg_px_from_history(
        self, inst_id: str, entry: float, opened_ts: float
    ) -> Optional[float]:
        if not inst_id or opened_ts <= 0:
            return None
        try:
            resp = self.client.get_positions_history(
                inst_type="SWAP", inst_id=inst_id, limit=20
            )
        except Exception as e:
            log.warning("positions-history close px %s: %s", inst_id, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        best_px: Optional[float] = None
        best_utime = -1
        for row in resp.get("data") or []:
            try:
                if str(row.get("instId") or "") != inst_id:
                    continue
                utime = int(row.get("uTime") or 0)
                if utime < opened_ms:
                    continue
                close_px = float(row.get("closeAvgPx") or 0)
                if close_px <= 0:
                    continue
                open_avg = float(row.get("openAvgPx") or 0)
                if entry > 0 and open_avg > 0:
                    rel = abs(open_avg - entry) / entry
                    if rel > 0.05:
                        continue
                if utime >= best_utime:
                    best_utime = utime
                    best_px = close_px
            except Exception:
                continue
        return best_px

    def _leg_close_avg_px(self, leg: dict[str, Any]) -> Optional[float]:
        inst, entry, _, opened_ts = self._leg_sl_prices(leg)
        px = self._leg_close_avg_px_from_fills(inst, opened_ts, side=self._leg_side(leg))
        if px is not None and px > 0:
            return px
        return self._leg_close_avg_px_from_history(inst, entry, opened_ts)

    def _leg_price_exit_verdict(self, leg: dict[str, Any]) -> Optional[bool]:
        """Infer SL vs TP from entry vs close price (side-aware)."""
        _, entry, sl_px, _ = self._leg_sl_prices(leg)
        tp_px = self._leg_tp_px(leg)
        close_px = self._leg_close_avg_px(leg)
        if (
            close_px is None
            or close_px <= 0
            or entry <= 0
            or sl_px <= 0
            or tp_px <= 0
        ):
            return None
        if self._leg_side(leg) == "long":
            sl_tol = float(sl_px) * 1.005
            tp_tol = float(tp_px) * 0.995
            if close_px <= sl_tol:
                return True
            if close_px >= tp_tol:
                return False
            dist_sl = abs(close_px - sl_px)
            dist_tp = abs(close_px - tp_px)
            if dist_sl < dist_tp:
                return True
            if dist_tp < dist_sl:
                return False
            if close_px < entry:
                return True
            if close_px > entry:
                return False
            return None
        sl_tol = float(sl_px) * 0.995
        tp_tol = float(tp_px) * 1.005
        if close_px >= sl_tol:
            return True
        if close_px <= tp_tol:
            return False
        dist_sl = abs(close_px - sl_px)
        dist_tp = abs(close_px - tp_px)
        if dist_sl < dist_tp:
            return True
        if dist_tp < dist_sl:
            return False
        if close_px > entry:
            return True
        if close_px < entry:
            return False
        return None

    def _leg_exit_verdict(
        self, leg: dict[str, Any], *, include_price: bool = False
    ) -> tuple[Optional[bool], str]:
        """Classify exit: True=SL, False=TP, None=inconclusive.

        Chase/split: check fills before algo history 鈥?TP algo ``effective`` only
        means the trigger armed a resting limit, not that TP closed the position.
        Legacy OCO: algo actualSide first, then fills, then price.
        """
        inst, entry, sl_px, opened_ts = self._leg_sl_prices(leg)
        side = self._leg_side(leg)
        fill_first = self._chase_protect_on() or self._use_split_protect()
        if fill_first:
            v = self._leg_fill_sl_verdict(
                inst,
                sl_px,
                opened_ts,
                entry=entry,
                tp_px=self._leg_tp_px(leg),
                side=side,
            )
            if v is not None:
                return v, "fills"
            v = self._leg_algo_exit_verdict(inst, opened_ts, side=side)
            if v is not None:
                return v, "algo"
        else:
            v = self._leg_algo_exit_verdict(inst, opened_ts, side=side)
            if v is not None:
                return v, "algo"
            v = self._leg_fill_sl_verdict(
                inst,
                sl_px,
                opened_ts,
                entry=entry,
                tp_px=self._leg_tp_px(leg),
                side=side,
            )
            if v is not None:
                return v, "fills"
        if include_price:
            v = self._leg_price_exit_verdict(leg)
            if v is not None:
                return v, "price"
        return None, ""

    def _leg_close_sl_fill_ts(self, leg: dict[str, Any]) -> Optional[float]:
        """Unix sec of SL(-like) close since open (cool anchor)."""
        inst, _, sl_px, opened_ts = self._leg_sl_prices(leg)
        if not inst or sl_px <= 0 or opened_ts <= 0:
            return None
        side = self._leg_side(leg)
        sl_ms = self._leg_algo_sl_trigger_ms(inst, opened_ts, side=side)
        if sl_ms is not None:
            return float(sl_ms) / 1000.0
        try:
            resp = self.client.get_fills(inst_type="SWAP", inst_id=inst, limit=50)
        except Exception as e:
            log.warning("fills for SL anchor %s: %s", inst, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        long_side = self._leg_side(leg) == "long"
        close_side = "sell" if long_side else "buy"
        thresh = float(sl_px) * (1.005 if long_side else 0.995)
        sl_ms: Optional[int] = None
        last_close_ms: Optional[int] = None
        for f in resp.get("data") or []:
            try:
                if str(f.get("instId") or "") != inst:
                    continue
                if str(f.get("side") or "").lower() != close_side:
                    continue
                t = int(f.get("fillTime") or f.get("ts") or 0)
                if t < opened_ms:
                    continue
                last_close_ms = t if last_close_ms is None else max(last_close_ms, t)
                px = float(f.get("fillPx") or 0)
                hit = px <= thresh if long_side else px >= thresh
                if hit:
                    sl_ms = t if sl_ms is None else min(sl_ms, t)
            except Exception:
                continue
        if sl_ms is not None:
            return float(sl_ms) / 1000.0
        if last_close_ms is not None:
            return float(last_close_ms) / 1000.0
        return None

    def _leg_closed_should_inst_cool(self, leg: dict[str, Any]) -> bool:
        """Whether to block same-inst re-entry (1h). Mirrors finalize SL/TP logic."""
        if not bool(self.cfg.sl_inst_cool_enabled):
            return False
        inst, _entry, _sl_px, opened_ts = self._leg_sl_prices(leg)
        if not inst or opened_ts <= 0:
            return False
        hit_sl, _src = self._resolve_final_hit_sl(leg)
        return bool(hit_sl)

    def _leg_closed_hit_sl(self, leg: dict[str, Any]) -> bool:
        """True if SL was hit (algo 鈫?fills 鈫?price 鈫?conservative)."""
        hit_sl, _src = self._resolve_final_hit_sl(leg)
        return bool(hit_sl)

    def _leg_fill_sl_verdict(
        self,
        inst_id: str,
        sl_px: float,
        opened_ts: float,
        *,
        entry: float = 0.0,
        tp_px: float = 0.0,
        side: str = "short",
    ) -> Optional[bool]:
        """SL from fills since open.

        Returns:
          True  鈥?close fill reached ~SL
          False 鈥?clear TP fill
          None  鈥?no evidence, or ambiguous manual close between entry and SL
        """
        if sl_px <= 0 or opened_ts <= 0:
            return None
        long_side = str(side).lower() == "long"
        close_side = "sell" if long_side else "buy"
        try:
            resp = self.client.get_fills(inst_type="SWAP", inst_id=inst_id, limit=50)
        except Exception as e:
            log.warning("fills for SL detect %s: %s", inst_id, e)
            return None
        opened_ms = int(float(opened_ts) * 1000.0)
        thresh = float(sl_px) * (1.005 if long_side else 0.995)
        # Ladder TP can sit 卤band around true tp% 鈥?widen detect to near-entry band edge
        band = float(getattr(self.cfg, "tp_limit_band_pct", 0.0) or 0.0)
        entry_f = float(entry or 0.0)
        tp_tol = 0.0
        if tp_px > 0:
            if long_side:
                edge = float(tp_px)
                if entry_f > 0 and band > 0:
                    tp_pct = float(getattr(self.cfg, "tp_pct", 0.0) or 0.0)
                    edge = min(edge, entry_f * (1.0 + max(0.0, tp_pct - band)))
                tp_tol = edge * 0.995
            else:
                edge = float(tp_px)
                if entry_f > 0 and band > 0:
                    tp_pct = float(getattr(self.cfg, "tp_pct", 0.0) or 0.0)
                    edge = max(edge, entry_f * (1.0 - max(0.0, tp_pct - band)))
                tp_tol = edge * 1.005
        saw_close = False
        saw_tp = False
        for f in resp.get("data") or []:
            try:
                if str(f.get("instId") or "") != inst_id:
                    continue
                if str(f.get("side") or "").lower() != close_side:
                    continue
                t = int(f.get("fillTime") or f.get("ts") or 0)
                if t < opened_ms:
                    continue
                saw_close = True
                px = float(f.get("fillPx") or 0)
                if long_side:
                    if px <= thresh:
                        return True
                    if tp_tol > 0 and px >= tp_tol:
                        saw_tp = True
                else:
                    if px >= thresh:
                        return True
                    if tp_tol > 0 and px <= tp_tol:
                        saw_tp = True
            except Exception:
                continue
        if saw_tp:
            return False
        if saw_close:
            return None
        return None

    def _leg_fill_hit_sl(
        self,
        inst_id: str,
        sl_px: float,
        opened_ts: float,
    ) -> bool:
        """True if a buy-to-close fill since open reached ~SL (exchange OCO)."""
        return self._leg_fill_sl_verdict(inst_id, sl_px, opened_ts) is True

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
                side = str(x.get("side") or "short")
                if inst in by_inst:
                    if not by_inst[inst].get("done"):
                        by_inst[inst]["entry"] = float(x.get("entry") or 0)
                        by_inst[inst]["sl"] = float(x.get("sl") or 0)
                        by_inst[inst]["tp"] = float(x.get("tp") or 0)
                        by_inst[inst]["side"] = side
                    else:
                        # Same session re-entry after prior leg closed on this inst.
                        by_inst[inst] = {
                            "inst_id": inst,
                            "entry": float(x.get("entry") or 0),
                            "sl": float(x.get("sl") or 0),
                            "tp": float(x.get("tp") or 0),
                            "side": side,
                            "done": False,
                        }
                else:
                    by_inst[inst] = {
                        "inst_id": inst,
                        "entry": float(x.get("entry") or 0),
                        "sl": float(x.get("sl") or 0),
                        "tp": float(x.get("tp") or 0),
                        "side": side,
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
                    "tp": float(x.get("tp") or 0),
                    "side": str(x.get("side") or "short"),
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
            "session_outcome %s sl_frac=%.2f (%s->%s) shadow=%s past5=%s",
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

    def _validate_sync_keep(
        self, keep: list[dict[str, Any]], *, now_ts: float
    ) -> list[dict[str, Any]]:
        """Re-check exchange vs keep (ghost legs after mid-sync consec flatten)."""
        from collections import defaultdict

        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for leg in keep:
            inst = str(leg.get("inst_id") or "")
            if inst:
                groups[(inst, self._leg_side(leg))].append(leg)
        out: list[dict[str, Any]] = []
        for (inst, side), legs in groups.items():
            exch_sz = self._position_sz(inst, side)
            if exch_sz < 0:
                out.extend(legs)
                continue
            total = sum(float(x.get("sz") or 0) for x in legs)
            if exch_sz + 1e-9 >= total:
                out.extend(legs)
                continue
            if any(self._leg_in_pos_grace(leg, now_ts=now_ts) for leg in legs):
                out.extend(legs)
                continue
            if exch_sz <= 1e-9:
                for leg in legs:
                    self._handle_leg_closed(inst, leg)
                continue
            legs.sort(key=lambda x: float(x.get("opened_ts") or 0), reverse=True)
            deficit = total - exch_sz
            min_sz = float(self._inst_meta(inst).get("minSz") or 1)
            for leg in legs:
                leg_sz = float(leg.get("sz") or 0)
                if deficit <= 1e-9:
                    out.append(leg)
                    continue
                if deficit + 1e-9 >= leg_sz:
                    deficit -= leg_sz
                    self._handle_leg_closed(inst, leg)
                    continue
                new_sz = leg_sz - deficit
                deficit = 0.0
                if new_sz + 1e-9 >= min_sz:
                    leg["sz"] = int(new_sz) if new_sz >= 1 else new_sz
                    out.append(leg)
                else:
                    self._handle_leg_closed(inst, leg)
        return out

    def _sync_open_from_exchange(self) -> None:
        """Reconcile legs with exchange; LIFO per inst when H00/H01 share a coin.

        Manual partial closes usually hit the newest leg first 鈥?attribute deficit
        newest鈫抩ldest so H01 closes are not booked onto an older H00 leg.
        Full wipe / SL still clears all legs for that inst.

        Strategy legs may be closed manually on the exchange 鈥?we drop local legs
        to match and lock that session so we do not re-enter the same window.
        Fresh opens within ``_POS_SYNC_GRACE_SEC`` are kept if pos still shows 0/lag.
        Does NOT adopt excess size (manual adds) 鈥?excess is flattened by
        ``_flatten_foreign_positions``.
        """
        from collections import defaultdict

        self._in_pos_sync = True
        self._deferred_consec_flat = False
        self._deferred_consec_side = ""
        try:
            now_ts = time.time()
            before_sessions = {
                str(leg.get("session_key") or "")
                for leg in self.state.open_legs
                if str(leg.get("session_key") or "")
            }

            groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for leg in self.state.open_legs:
                groups[(str(leg["inst_id"]), self._leg_side(leg))].append(leg)

            keep: list[dict[str, Any]] = []
            for (inst, side), legs in groups.items():
                # Newest first: manual reduce 鈫?drop H01 before H00 when sizes shrink
                legs.sort(key=lambda x: float(x.get("opened_ts") or 0), reverse=True)
                exch_sz = self._position_sz(inst, side)
                if exch_sz < 0:
                    keep.extend(legs)
                    continue

                total_leg = sum(float(x.get("sz") or 0) for x in legs)
                if exch_sz + 1e-9 >= total_leg:
                    # Keep local sizes; any exchange excess is foreign 鈫?flatten later
                    keep.extend(legs)
                    continue

                # Pos lag after fresh open: keep all legs for this inst
                if any(self._leg_in_pos_grace(leg, now_ts=now_ts) for leg in legs):
                    log.warning(
                        "pos sync grace %s exch=%.4f local=%.4f 鈥?keep legs (fill lag?)",
                        inst,
                        exch_sz,
                        total_leg,
                    )
                    keep.extend(legs)
                    continue

                if exch_sz <= 0:
                    for leg in legs:
                        if self._leg_is_stale_ghost(leg):
                            log.warning(
                                "drop stale ghost leg %s session=%s opened=%s "
                                "(no consec SL)",
                                inst,
                                leg.get("session_key"),
                                leg.get("opened_ts"),
                            )
                            leg["_closed_finalized"] = True
                            leg["_outcome_recorded"] = True
                            continue
                        log.info(
                            "strategy leg closed on exchange %s session=%s",
                            inst,
                            leg.get("session_key"),
                        )
                        self._handle_leg_closed(inst, leg)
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
                        log.info(
                            "strategy leg reduced on exchange %s session=%s sz=%s",
                            inst,
                            leg.get("session_key"),
                            leg_sz,
                        )
                        self._handle_leg_closed(inst, leg)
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
                        log.info(
                            "strategy leg dust-closed on exchange %s session=%s",
                            inst,
                            leg.get("session_key"),
                        )
                        self._handle_leg_closed(inst, leg)

            keep = self._validate_sync_keep(keep, now_ts=now_ts)
            self.state.open_legs = keep

            # Full board closed externally 鈫?lock session (avoid same-window re-entry)
            after_sessions = {
                str(leg.get("session_key") or "")
                for leg in self.state.open_legs
                if str(leg.get("session_key") or "")
            }
            for sk in before_sessions:
                if sk and sk not in after_sessions and sk not in self.state.sessions_done:
                    log.warning(
                        "session %s fully closed on exchange 鈥?lock (no re-entry this window)",
                        sk,
                    )
                    self._mark_session_done(sk)
        finally:
            self._in_pos_sync = False
        if self._deferred_consec_flat:
            self._deferred_consec_flat = False
            side = str(getattr(self, "_deferred_consec_side", "") or "")
            self._deferred_consec_side = ""
            if bool(self.cfg.consec_sl_flat) and side and self.state.open_legs:
                self._flatten_day_sl_losers(side, "consec_flat")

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
                # unknown side tag 鈥?use sign
                if raw > 0:
                    slot["long"] += raw
                else:
                    slot["short"] += abs(raw)
        return out

    def _close_long_full(self, inst_id: str) -> bool:
        """Wipe unknown long side (not in local legs / not funding hedge)."""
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
            log.error("close foreign LONG %s: %s -> try market sell", inst_id, e)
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
                    "sz": self._fmt_sz(inst_id, float(long_sz)),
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

    def _inst_in_open_grace(self, inst_id: str, side: Optional[str] = None) -> bool:
        """True if strategy just opened this inst(+side) (pos may lag; do not orphan-flatten)."""
        now_ts = time.time()
        want = None
        if side:
            want = "long" if str(side).lower() == "long" else "short"
        for leg in self.state.open_legs:
            if str(leg.get("inst_id") or "") != inst_id:
                continue
            if want and self._leg_side(leg) != want:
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
                "sz": self._fmt_sz(inst_id, float(use_sz)),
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
            log.warning("orphan close_position %s: %s -> market reduce", inst_id, e)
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
                "orphan SHORT %s via=%s 鈥?pos lookup failed; retry next tick",
                inst_id,
                closed_via,
            )
            return False
        if left > 1e-9:
            log.warning(
                "orphan SHORT %s still left=%.4f after %s 鈥?market reduce",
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
        """No manual opens: orphan/excess per side; keep strategy longs in open_legs."""
        if self.cfg.dry_run:
            return
        if self._state_file_missing:
            bad = self._untracked_any_exposure()
            if bad:
                detail = ", ".join(f"{i}:{s}:{e:.4f}" for i, s, e in bad[:6])
                log.error(
                    "state file missing 鈥?skip foreign flatten (untracked: %s). "
                    "Restore %s before trading.",
                    detail,
                    self._state_path(),
                )
                return
        local_short: dict[str, float] = {}
        local_long: dict[str, float] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if not inst:
                continue
            sz = float(leg.get("sz") or 0)
            if self._leg_side(leg) == "long":
                local_long[inst] = local_long.get(inst, 0.0) + sz
            else:
                local_short[inst] = local_short.get(inst, 0.0) + sz

        exposures = self._swap_exposures()
        if not exposures and not local_short and not local_long:
            return
        reattach: set[tuple[str, str]] = set()
        hedge = self._hedge_insts()
        for inst, sides in exposures.items():
            long_sz = float(sides.get("long") or 0)
            short_sz = float(sides.get("short") or 0)
            expected_l = float(local_long.get(inst) or 0)
            if long_sz > 1e-9 and inst not in hedge:
                excess_l = long_sz - expected_l
                if expected_l <= 1e-9:
                    if self._inst_in_open_grace(inst, "long") and self._has_strategy_pending_order(
                        inst
                    ):
                        log.warning(
                            "orphan LONG %s exch=%.4f mid-fill grace 鈥?skip flatten",
                            inst,
                            long_sz,
                        )
                    elif self._inst_in_open_grace(inst, "long"):
                        log.warning(
                            "orphan LONG %s exch=%.4f local=0 but open grace 鈥?skip",
                            inst,
                            long_sz,
                        )
                    else:
                        log.warning(
                            "foreign/manual LONG %s exch=%.4f local=0 鈥?flatten all",
                            inst,
                            long_sz,
                        )
                        if not self._close_long_full(inst):
                            log.error("failed flatten orphan LONG %s", inst)
                elif excess_l > 1e-6:
                    log.warning(
                        "foreign/manual excess LONG %s excess=%.4f (exch=%.4f local=%.4f) 鈥?reduce",
                        inst,
                        excess_l,
                        long_sz,
                        expected_l,
                    )
                    ok = self._close_inst(inst, sz=excess_l, side="long")
                    if ok and self._inst_local_legs(inst, "long"):
                        reattach.add((inst, "long"))
                    elif not ok:
                        log.error("failed reduce excess LONG %s", inst)
            expected = float(local_short.get(inst) or 0)
            excess = short_sz - expected
            if excess <= 1e-6:
                continue
            if expected <= 1e-9:
                if self._inst_in_open_grace(inst, "short") and self._has_strategy_pending_order(
                    inst
                ):
                    log.warning(
                        "orphan SHORT %s exch=%.4f mid-fill grace 鈥?skip flatten",
                        inst,
                        short_sz,
                    )
                    continue
                if self._inst_in_open_grace(inst, "short"):
                    log.warning(
                        "orphan SHORT %s exch=%.4f local=0 but open grace 鈥?skip",
                        inst,
                        short_sz,
                    )
                    continue
                log.warning(
                    "foreign/manual SHORT %s exch=%.4f local=0 鈥?flatten all",
                    inst,
                    short_sz,
                )
                ok = self._flatten_orphan_short(inst, short_sz)
                if not ok:
                    log.error("failed flatten orphan SHORT %s", inst)
            else:
                log.warning(
                    "foreign/manual excess SHORT %s excess=%.4f (exch=%.4f local=%.4f) 鈥?reduce",
                    inst,
                    excess,
                    short_sz,
                    expected,
                )
                ok = self._close_inst(inst, sz=excess, side="short")
                if ok and self._inst_local_legs(inst, "short"):
                    reattach.add((inst, "short"))
                elif not ok:
                    log.error("failed reduce excess SHORT %s", inst)
        for inst, side in reattach:
            self._reattach_sl_remaining(inst, side)

    def _cancel_foreign_pending_orders(self) -> None:
        """Cancel live SWAP orders not tagged with strategy clOrdId prefix.

        Never cancel close-side orders on instruments we still hold 鈥?OKX may
        spawn TP/SL limit children without our ``bc`` clOrdId after trigger.
        """
        if self.cfg.dry_run:
            return
        owned: dict[str, set[str]] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if not inst:
                continue
            owned.setdefault(inst, set()).add(self._leg_side(leg))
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
            sides = owned.get(inst) or set()
            if sides:
                o_side = str(o.get("side") or "").lower()
                ps = str(o.get("posSide") or "").lower()
                keep = False
                if "short" in sides and o_side == "buy" and ps in {"short", "net", ""}:
                    keep = True
                if "long" in sides and o_side == "sell" and ps in {"long", "net", ""}:
                    keep = True
                if keep:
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

    def _shadow_leg_hit_sl(
        self, inst_id: str, entry: float, opened_ts: float, side: str = "short"
    ) -> bool:
        if entry <= 0:
            return False
        if str(side).lower() == "long":
            sl_px = entry * (1.0 - float(self.cfg.sl_pct))
        else:
            sl_px = entry * (1.0 + float(self.cfg.sl_pct))
        return self._leg_path_hit_sl(inst_id, entry, sl_px, opened_ts, side=side)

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
                hit = self._shadow_leg_hit_sl(
                    inst, entry, opened_ts, side=self._leg_side(leg)
                )
                self._track_mark(sk, inst, hit_sl=hit)

    def _flatten_legs(self, legs: list[dict[str, Any]], reason: str) -> int:
        if not legs:
            return 0
        drop_ids = {id(x) for x in legs}
        n = 0
        remain: list[dict[str, Any]] = []
        touched: set[tuple[str, str]] = set()
        for leg in self.state.open_legs:
            if id(leg) not in drop_ids:
                remain.append(leg)
                continue
            side = self._leg_side(leg)
            ok = self._close_inst(
                str(leg["inst_id"]),
                sz=float(leg.get("sz") or 0) or None,
                side=side,
            )
            n += int(ok)
            if not ok:
                remain.append(leg)
            else:
                # intentional flatten / max-hold — not counted as SL
                self._track_mark(str(leg.get("session_key") or ""), str(leg["inst_id"]), hit_sl=False)
                touched.add((str(leg["inst_id"]), side))
                self._mark_fills_ok_after()
                if str(reason or "") == "div_exit":
                    self._mark_div_cool(str(leg["inst_id"]))
                self._mark_bj01_h0_long_div(leg, reason=str(reason or ""))
                self._mark_bj01_next_hour_long_cool(leg, reason=str(reason or ""))
        self.state.open_legs = remain
        for inst, side in touched:
            if self._inst_local_legs(inst, side):
                self._reattach_sl_remaining(inst, side)
        log.info(
            "flatten reason=%s target=%s closed=%s remain=%s",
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
        """Entry window is minute 0..7; near end 鈫?may lock failed session."""
        dt = now or datetime.now(BJ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BJ)
        else:
            dt = dt.astimezone(BJ)
        return int(dt.minute) >= 7

    def _loss_streak_blocked(self) -> Optional[str]:
        if not bool(self.cfg.loss_day_streak_enabled):
            return None
        cap = int(self.cfg.loss_day_streak_cap or 0)
        if cap <= 0:
            return None
        streak = int(self.state.loss_day_streak or 0)
        if streak >= cap:
            return f"loss_day_streak={streak}>={cap}"
        return None

    def _ensure_bj_day(self, eq: float, now: datetime) -> Optional[str]:
        """Roll BJ calendar day always. Returns loss-streak block reason or None.

        Prior-day PnL uses persisted ``day_mark_eq`` (last equity while that day
        was active), not the first tick of the new day 鈥?so offline overnight
        gaps are not dumped into yesterday's streak.
        """
        if now.tzinfo is None:
            now = now.replace(tzinfo=BJ)
        else:
            now = now.astimezone(BJ)
        key = now.strftime("%Y-%m-%d")
        prev = str(self.state.day_key or "")
        eq_f = float(eq) if float(eq) > 0 else 0.0
        if prev and prev != key:
            start = float(self.state.day_start_eq or 0)
            end = float(self.state.day_mark_eq or 0)
            if end <= 0:
                log.warning(
                    "BJ day roll %s鈫?s missing day_mark_eq 鈥?skip loss-day streak",
                    prev,
                    key,
                )
            elif start > 0:
                day_pnl = end - start
                self.state.day_end_eq_prev = end
                if day_pnl < 0:
                    self.state.loss_day_streak = int(self.state.loss_day_streak or 0) + 1
                    log.warning(
                        "loss-day streak +1 pnl=%.2f end=%.2f start=%.2f streak=%d (%s->%s)",
                        day_pnl,
                        end,
                        start,
                        self.state.loss_day_streak,
                        prev,
                        key,
                    )
                else:
                    self.state.loss_day_streak = 0
                    log.info(
                        "loss-day streak reset pnl=%.2f end=%.2f start=%.2f (%s->%s)",
                        day_pnl,
                        end,
                        start,
                        prev,
                        key,
                    )
            self.state.day_sl_count = 0
            self.state.day_melted = False
            self.state.fullbook_loss_blocked = False
            self.state.fullbook_loss_since = 0.0
            self.state.major_block_day = ""
            self.state.btc_bj_day_open = 0.0
            self.state.btc_bj_day_open_key = ""
            self.state.eth_bj_day_open = 0.0
            self.state.eth_bj_day_open_key = ""
            self.state.sol_bj_day_open = 0.0
            self.state.sol_bj_day_open_key = ""
            self.state.hedge_flow_side = ""
            self.state.hedge_flow_day = ""
            self.state.day_regime_tight = False
            self.state.day_trail_wide = bool(
                getattr(self.cfg, "trail_wide_if_acct_green", False)
            )
            self.state.short_sl_board_cool_day = ""
            self.state.day_up_freeze_day = ""
            self.state.day_up_freeze_mode = ""
            self.state.day_up_freeze_rets = {}
            self.state.day_up_freeze_vols = {}
            self.state.day_up_dom_ok = ""
            self.state.day_up_dom_hour = ""
            self.state.thr_no_entry_day = ""
            if bool(getattr(self.cfg, "daily_reset_cool", False)):
                n_sl = len(self.state.sl_inst_cool_until or {})
                n_tr = len(self.state.trail_cool_until or {})
                had_consec = (
                    float(self.state.consec_sl_cool_until or 0) > 0
                    or int(self.state.consec_sl_streak or 0) > 0
                )
                self.state.sl_inst_cool_until = {}
                self.state.trail_cool_until = {}
                self.state.consec_sl_cool_until = 0.0
                self.state.consec_sl_streak = 0
                self._consec_flat_side = ""
                if n_sl or n_tr or had_consec:
                    log.info(
                        "BJ day roll clear cools sl=%s trail=%s consec=%s (%s->%s)",
                        n_sl,
                        n_tr,
                        int(had_consec),
                        prev,
                        key,
                    )
            if bool(getattr(self.cfg, "flat_all_bj_open", False)) and self.state.open_legs:
                try:
                    n = self._flatten_session_legs("bj_day_open_flat")
                    log.warning("BJ open flat_all n=%s (%s->%s)", n, prev, key)
                except Exception as e:
                    log.warning("BJ open flat: %s", e)
                self._clear_bj_carry()
            elif bool(getattr(self.cfg, "flat_bj_carry_1h", False)) and self.state.open_legs:
                # Keep overnight legs through first BJ 1H; eval at that bar close.
                self._arm_bj_carry_1h(key, now)
            elif bool(getattr(self.cfg, "flat_loss_bj_open", False)) and self.state.open_legs:
                try:
                    n = self._flatten_loss_legs_bj_open()
                    log.warning("BJ open flat_loss n=%s (%s->%s)", n, prev, key)
                except Exception as e:
                    log.warning("BJ open flat_loss: %s", e)
                self._clear_bj_carry()
            else:
                self._clear_bj_carry()
            self.state.day_start_eq = eq_f
            self.state.day_peak_eq = eq_f
            self.state.day_mark_eq = eq_f
            self.state.day_key = key
        elif not prev:
            self.state.day_key = key
            if eq_f > 0:
                if float(self.state.day_start_eq or 0) <= 0:
                    self.state.day_start_eq = eq_f
                if float(self.state.day_peak_eq or 0) <= 0:
                    self.state.day_peak_eq = eq_f
                self.state.day_mark_eq = eq_f
        else:
            if eq_f > 0:
                self.state.day_mark_eq = eq_f
                if float(self.state.day_start_eq or 0) <= 0:
                    self.state.day_start_eq = eq_f
                if float(self.state.day_peak_eq or 0) <= 0:
                    self.state.day_peak_eq = eq_f
                elif eq_f > float(self.state.day_peak_eq or 0):
                    self.state.day_peak_eq = eq_f
        if float(self.state.day_start_eq or 0) <= 0 and eq_f > 0:
            self.state.day_start_eq = eq_f
            self.state.day_mark_eq = eq_f
        if float(self.state.day_peak_eq or 0) <= 0 and eq_f > 0:
            self.state.day_peak_eq = eq_f
        return self._loss_streak_blocked()

    def _refresh_trend_closes(
        self, *, force: bool = False, light: bool = True
    ) -> None:
        """BJ daily closes from 1H bars (same construction as BT).

        light=True (default): disk/gap only 鈥?never block the hot path on tip/network.
        Background tip refresh may update cache later. Never mix 1H rows with 1D UTC.
        """
        now_ts = time.time()
        inst = str(self.cfg.trend_inst or "BTC-USDT-SWAP")
        if (
            not force
            and self._trend_closes
            and self._trend_closes_inst == inst
            and (now_ts - float(self._trend_closes_ts or 0)) < 3600.0
        ):
            return
        if self._trend_closes_inst and self._trend_closes_inst != inst:
            self._trend_closes = []
            self._trend_closes_ts = 0.0
            self._regime_ok = False
        need_1h = 220 * 24
        rows: list[tuple[int, float]] = []
        try:
            raw = ensure_candles(
                inst, "1H", limit=need_1h, refresh_tip=not bool(light)
            )
            for r in raw or []:
                try:
                    rows.append((int(r[0]), float(r[4])))
                except Exception:
                    continue
        except Exception as e:
            log.warning("trend 1H candles %s: %s", inst, e)
        closes = build_bj_daily_closes(rows) if rows else []
        # Prefer pure 1H BJ path. Only if too short, replace with 1D-only (no append).
        if len(closes) < int(self.cfg.trend_ma_slow or 200):
            rows_d: list[tuple[int, float]] = []
            try:
                resp = self.client.get_candles(inst, bar="1D", limit=300)
                for r in resp.get("data") or []:
                    try:
                        rows_d.append((int(r[0]), float(r[4])))
                    except Exception:
                        continue
            except Exception as e2:
                log.warning("trend 1D fallback %s: %s", inst, e2)
            if len(rows_d) < 50 and not light:
                try:
                    raw_d = ensure_candles(inst, "1D", limit=300, refresh_tip=True)
                    for r in raw_d or []:
                        try:
                            rows_d.append((int(r[0]), float(r[4])))
                        except Exception:
                            continue
                except Exception as e3:
                    log.warning("trend ensure 1D %s: %s", inst, e3)
            if rows_d:
                closes = build_bj_daily_closes(rows_d)
                log.warning(
                    "trend using 1D-only closes n_days=%d inst=%s (1H BJ insufficient)",
                    len(closes),
                    inst,
                )
        if closes:
            self._trend_closes = closes
            self._trend_closes_ts = now_ts
            self._trend_closes_inst = inst
            log.info(
                "trend closes n_days=%d src_bars=%d inst=%s light=%s",
                len(self._trend_closes),
                len(rows) if rows else 0,
                inst,
                bool(light),
            )
        if light and not self._trend_bg_started:
            self._trend_bg_started = True
            threading.Thread(
                target=self._trend_bg_refresh,
                daemon=True,
                name="trend-refresh",
            ).start()

    def _trend_bg_refresh(self) -> None:
        """Warm tip/gap for trend_inst without blocking ticks."""
        try:
            time.sleep(0.5)
            self._refresh_trend_closes(force=True, light=False)
        except Exception as e:
            log.warning("trend bg refresh: %s", e)
        finally:
            # allow another bg pass after cache TTL
            time.sleep(2.0)
            self._trend_bg_started = False

    def _regime_now(self, day_str: str, *, light: bool = True) -> str:
        if not bool(self.cfg.trend_dir_enabled):
            self._regime_ok = True
            return ""
        prev = str(self.state.last_regime or "")
        self._refresh_trend_closes(light=bool(light))
        need = max(2, int(self.cfg.trend_ma_slow or 200))
        n_prior = sum(1 for d, _c in (self._trend_closes or []) if d < day_str)
        if n_prior < need:
            self._regime_ok = False
            if prev in {"bull", "bear", "range"}:
                log.warning(
                    "regime data short n=%d need=%d 鈥?keep last=%s (fail-closed entries)",
                    n_prior,
                    need,
                    prev,
                )
                return prev
            log.warning(
                "regime data short n=%d need=%d 鈥?no last regime; block new entries",
                n_prior,
                need,
            )
            return ""
        regime = trend_regime_at(
            self._trend_closes or [],
            day_str,
            ma_fast=int(self.cfg.trend_ma_fast or 50),
            ma_slow=int(self.cfg.trend_ma_slow or 200),
            rule=str(self.cfg.trend_regime_rule or "stack"),
        )
        self._regime_ok = True
        self.state.last_regime = regime
        return regime

    def _day_flow_on(self) -> bool:
        m = str(getattr(self.cfg, "day_flow_mode", "off") or "off").strip().lower()
        return m not in {"", "off", "0", "false", "none"}

    def _trail_on(self) -> bool:
        return float(getattr(self.cfg, "trail_arm", 0) or 0) > 0

    def _ensure_eth_bj_day_open(self, day_str: str) -> float | None:
        return self._ensure_inst_bj_day_open("ETH-USDT-SWAP", day_str)

    def _ensure_btc_bj_day_open(self, day_str: str) -> float | None:
        return self._ensure_inst_bj_day_open("BTC-USDT-SWAP", day_str)

    def _ensure_sol_bj_day_open(self, day_str: str) -> float | None:
        return self._ensure_inst_bj_day_open("SOL-USDT-SWAP", day_str)

    def _bj_day_open_state_slot(
        self, inst: str
    ) -> tuple[str, str]:
        """Return (px_attr, key_attr) on self.state for this major."""
        u = str(inst or "").upper()
        if u.startswith("ETH"):
            return "eth_bj_day_open", "eth_bj_day_open_key"
        if u.startswith("SOL"):
            return "sol_bj_day_open", "sol_bj_day_open_key"
        return "btc_bj_day_open", "btc_bj_day_open_key"

    def _fetch_bj_day_open_1m(self, inst: str, day_t0_ms: int) -> float | None:
        """BJ day first 1m open near midnight (BT ``_day_open_px_1m``)."""
        t0 = int(day_t0_ms)
        now_ms = int(time.time() * 1000)
        for span in (600_000, 3_600_000):
            t1 = min(t0 + span, now_ms + 60_000)
            if t1 <= t0:
                continue
            rows: list = []
            try:
                pages = min(4, max(2, (span + 60_000) // 60_000))
                rows = fetch_history_candles(
                    inst,
                    "1m",
                    after_ms=t0,
                    before_ms=t1,
                    limit=100,
                    pause=0.02,
                    max_pages=pages,
                    max_retries=3,
                ) or []
            except Exception as e:
                log.warning("bj day open 1m history %s span=%s: %s", inst, span, e)
            if not rows:
                try:
                    rows = fetch_tip_candles(inst, "1m", limit=30) or []
                except Exception as e:
                    log.warning("bj day open 1m tip %s: %s", inst, e)
                    rows = []
            best_ts: int | None = None
            best_o = 0.0
            for r in rows:
                try:
                    rt = int(float(r[0]))
                    o = float(r[1])
                except Exception:
                    continue
                if rt + 60_000 <= t0:
                    continue
                if rt >= t0 and rt < t0 + span and o > 0:
                    if best_ts is None or rt < best_ts:
                        best_ts = rt
                        best_o = o
            if best_o > 0:
                return float(best_o)
        return None

    def _ensure_inst_bj_day_open(self, inst: str, day_str: str) -> float | None:
        """Sticky BJ calendar day-open for one major (first 1m open)."""
        px_attr, key_attr = self._bj_day_open_state_slot(inst)
        key = f"{day_str}|bj1m"
        if str(getattr(self.state, key_attr, "") or "") == key:
            px = float(getattr(self.state, px_attr, 0) or 0)
            return px if px > 0 else None
        mem_key = f"{inst}|{key}"
        hit = float(_BJ_DAY_OPEN_MEM.get(mem_key) or 0.0)
        if hit > 0:
            setattr(self.state, px_attr, hit)
            setattr(self.state, key_attr, key)
            return hit
        with _BJ_DAY_OPEN_LOCK:
            hit = float(_BJ_DAY_OPEN_MEM.get(mem_key) or 0.0)
            if hit > 0:
                setattr(self.state, px_attr, hit)
                setattr(self.state, key_attr, key)
                return hit
            px = self._resolve_bj_day_open(inst, day_str)
            if px is None or float(px) <= 0:
                log.warning("bj day open 1m missing %s day=%s", inst, day_str)
                return None
            _BJ_DAY_OPEN_MEM[mem_key] = float(px)
            setattr(self.state, px_attr, float(px))
            setattr(self.state, key_attr, key)
            log.info("bj day open 1m %s %s = %.8f", inst.split("-")[0], day_str, px)
            return float(px)

    def _warm_bj_day_opens(self) -> None:
        """Resolve BTC/ETH/SOL day opens before t59. Later checks read memory."""
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        t0 = time.time()
        n = 0
        for inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
            try:
                px = self._ensure_inst_bj_day_open(inst, day)
            except Exception as e:
                log.warning("bj day open warm %s: %s", inst, e)
                px = None
            if px and float(px) > 0:
                n += 1
        log.info(
            "bj day open warm day=%s n=%d sec=%.2f",
            day,
            n,
            time.time() - t0,
        )

    def _resolve_bj_day_open(self, inst: str, day_str: str) -> float | None:
        """First 1m open of the BJ day. Not used on the t59 path once warmed."""
        try:
            dt0 = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=BJ)
            t0 = int(dt0.timestamp() * 1000)
        except Exception:
            return None
        px = None
        # Within 2 minutes of midnight the ticker is the day open.
        try:
            last = float((self._px_last or {}).get(str(inst)) or 0)
        except Exception:
            last = 0.0
        now_ms = int(time.time() * 1000)
        if last > 0 and now_ms < t0 + 120_000:
            px = last
            log.info(
                "bj day open ticker %s %s = %.8f (skip 1m load on hour-open)",
                inst.split("-")[0],
                day_str,
                px,
            )
        if px is None or float(px) <= 0:
            try:
                tip = fetch_tip_candles(str(inst), "1m", limit=12) or []
                best_ts: int | None = None
                best_o = 0.0
                t1 = t0 + 600_000
                for r in tip:
                    try:
                        rt = int(float(r[0]))
                        o = float(r[1])
                    except Exception:
                        continue
                    if o > 0 and t0 <= rt < t1 and (best_ts is None or rt < best_ts):
                        best_ts = rt
                        best_o = o
                if best_o > 0:
                    px = float(best_o)
            except Exception:
                pass
        # Last 120 1m bars only cover ~2h. Later hours cannot see 00:00 there,
        # and the store is the full multi-year file (BTC ~94MB).
        if (px is None or float(px) <= 0) and now_ms <= t0 + 120 * 60_000:
            try:
                stored = load_stored_candles(str(inst), "1m") or []
                best_ts = None
                best_o = 0.0
                t1 = t0 + 600_000
                chunk = stored[-120:] if len(stored) > 120 else stored
                for r in chunk:
                    try:
                        rt = int(float(r[0]))
                        o = float(r[1])
                    except Exception:
                        continue
                    if o > 0 and t0 <= rt < t1 and (best_ts is None or rt < best_ts):
                        best_ts = rt
                        best_o = o
                if best_o > 0:
                    px = float(best_o)
            except Exception:
                px = None
        if px is None or float(px) <= 0:
            px = self._fetch_bj_day_open_1m(inst, t0)
        if px is None or float(px) <= 0:
            return None
        return float(px)

    def _inst_day_ret(self, inst: str, day_str: str) -> float | None:
        """Closed 1m close / BJ-day 1m open − 1. Each major uses its own day open."""
        u = str(inst or "").upper()
        if u.startswith("ETH"):
            o0 = self._ensure_eth_bj_day_open(day_str)
        elif u.startswith("SOL"):
            o0 = self._ensure_sol_bj_day_open(day_str)
        else:
            o0 = self._ensure_btc_bj_day_open(day_str)
        if o0 is None or float(o0) <= 0:
            return None
        last = self._closed_1m_close(inst)
        if last <= 0:
            return None
        return float(last) / float(o0) - 1.0

    def _majors_day_rets(
        self, day_str: str
    ) -> tuple[float | None, float | None, float | None]:
        return (
            self._inst_day_ret("BTC-USDT-SWAP", day_str),
            self._inst_day_ret("ETH-USDT-SWAP", day_str),
            self._inst_day_ret("SOL-USDT-SWAP", day_str),
        )

    def _trail_is_wide(self) -> bool:
        """Trail generosity. Account-green mode does not change entries."""
        if bool(getattr(self.cfg, "trail_wide_if_acct_green", False)):
            start = float(self.state.day_start_eq or 0)
            eq = float(getattr(self, "_last_total_eq", 0) or 0)
            if start <= 0 or eq <= 0:
                self.state.day_trail_wide = True
                return True
            ret = eq / start - 1.0
            if self.state.day_trail_wide:
                if ret <= -0.01:
                    self.state.day_trail_wide = False
            elif ret >= -0.005:
                self.state.day_trail_wide = True
            return bool(self.state.day_trail_wide)
        mult = float(getattr(self.cfg, "day_loose_thr_mult", 1.0) or 1.0)
        if mult <= 1.0:
            return self._day_is_loose()
        side = str(self.state.hedge_flow_side or "").lower()
        thr = float(getattr(self.cfg, "day_regime_red_thr", 0) or 0)
        if thr <= 0:
            thr = float(self.cfg.day_flow_btc_thr or 0.005)
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        btc_r, eth_r, sol_r = self._majors_day_rets(day)
        hi = thr * mult
        if side == "long":
            at_hi = majors_thr_long(btc_r, eth_r, hi, sol_ret=sol_r)
            at_lo = majors_thr_long(btc_r, eth_r, thr, sol_ret=sol_r)
        elif side == "short":
            at_hi = majors_thr_short(btc_r, eth_r, hi, sol_ret=sol_r)
            at_lo = majors_thr_short(btc_r, eth_r, thr, sol_ret=sol_r)
        else:
            self.state.day_trail_wide = False
            return False
        if self.state.day_trail_wide:
            if not at_lo:
                self.state.day_trail_wide = False
        elif at_hi:
            self.state.day_trail_wide = True
        return bool(self.state.day_trail_wide)

    def _eff_trail_arm_gap(self) -> tuple[float, float]:
        """Loose day may widen trail (BT day_green_trail_*)."""
        arm = float(self.cfg.trail_arm or 0)
        gap = float(self.cfg.trail_gap or 0.005)
        if bool(getattr(self.cfg, "day_pnl_regime", False)) and self._trail_is_wide():
            ga = float(getattr(self.cfg, "day_green_trail_arm", 0) or 0)
            gg = float(getattr(self.cfg, "day_green_trail_gap", 0) or 0)
            if ga > 0:
                arm = ga
            if gg > 0:
                gap = gg
        return arm, gap

    def _day_is_loose(self) -> bool:
        """majors_align: loose only when majors confirm current hedge side.

        Prefer ``_entry_loose_snap`` (:59 preprocess) — no tip. Matches the
        current BJ hour or the upcoming hour (still in :59). Tip fallback only
        when that snap is missing (restart / non-entry hours).
        """
        if not bool(getattr(self.cfg, "day_pnl_regime", False)):
            return False
        anchor = str(getattr(self.cfg, "day_regime_anchor", "") or "majors_align")
        if anchor != "majors_align":
            return not bool(self.state.day_regime_tight)
        side = str(self.state.hedge_flow_side or "").lower()
        thr = float(getattr(self.cfg, "day_regime_red_thr", 0) or 0)
        if thr <= 0:
            thr = float(self.cfg.day_flow_btc_thr or 0.005)
        recover = float(getattr(self.cfg, "day_regime_recover_thr", 0) or 0)
        if recover <= 0:
            recover = max(0.5 * thr, 0.002)
        now_ms = int(time.time() * 1000)
        cur_hour = (now_ms // 3600_000) * 3600_000
        next_hour = cur_hour + 3600_000
        snap = getattr(self, "_entry_loose_snap", None)
        if isinstance(snap, dict):
            snap_hts = int(snap.get("hour_ts") or 0)
            if snap_hts in (cur_hour, next_hour):
                btc_r, eth_r, sol_r = snap.get("rets") or (None, None, None)
                return self._loose_side_confirm(
                    side, btc_r, eth_r, sol_r, thr, recover
                )
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        btc_r, eth_r, sol_r = self._majors_day_rets(day)
        return self._loose_side_confirm(side, btc_r, eth_r, sol_r, thr, recover)

    def _loose_side_confirm(
        self,
        side: str,
        btc_r: float | None,
        eth_r: float | None,
        sol_r: float | None,
        thr: float,
        recover: float,
    ) -> bool:
        """Sticky majors_align check. ``side`` is this hour's hedge side."""
        if side == "long":
            conf_hi = majors_thr_long(btc_r, eth_r, thr, sol_ret=sol_r)
            conf_lo = majors_thr_long(btc_r, eth_r, recover, sol_ret=sol_r)
        elif side == "short":
            conf_hi = majors_thr_short(btc_r, eth_r, thr, sol_ret=sol_r)
            conf_lo = majors_thr_short(btc_r, eth_r, recover, sol_ret=sol_r)
        else:
            self.state.day_regime_tight = True
            return False
        if self.state.day_regime_tight:
            if conf_lo:
                self.state.day_regime_tight = False
        else:
            if not conf_hi:
                self.state.day_regime_tight = True
        return not bool(self.state.day_regime_tight)

    def _warm_entry_loose_snap(self, hour_ts: int) -> None:
        """During minute :59, store majors' day returns from the 1m that closed at :59.

        The bar that opens at :59 is not closed until the hour. Entry reuses this
        snapshot and does not fetch again at :00.
        """
        hour_ts = int(hour_ts)
        prev = getattr(self, "_entry_loose_snap", None)
        if isinstance(prev, dict) and int(prev.get("hour_ts") or 0) == hour_ts:
            return
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        t0 = time.time()
        rets: list[float | None] = []
        bars: list[int] = []
        for inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
            bar = self._closed_1m_bar(inst)
            o0 = self._ensure_inst_bj_day_open(inst, day)
            bar_ts = int(bar[0]) if bar else 0
            ret = None
            if bar and o0 and float(o0) > 0 and float(bar[4]) > 0:
                ret = float(bar[4]) / float(o0) - 1.0
            rets.append(ret)
            bars.append(bar_ts)
        self._entry_loose_snap = {
            "hour_ts": hour_ts,
            "day": day,
            "rets": tuple(rets),
            "bar_ts": tuple(bars),
        }

        def _fmt(x: float | None) -> str:
            return "None" if x is None else f"{float(x):+.4f}"

        bar_s = ""
        if bars and bars[0] > 0:
            bar_s = datetime.fromtimestamp(bars[0] / 1000.0, tz=BJ).strftime("%H:%M")
        log.info(
            "loose day snap hour_ts=%s bar=%s btc=%s eth=%s sol=%s sec=%.2f",
            hour_ts,
            bar_s or "-",
            _fmt(rets[0]),
            _fmt(rets[1]),
            _fmt(rets[2]),
            time.time() - t0,
        )

    def _maybe_hedge_flip_reclaim(self, want: str) -> None:
        """BT maybe_hedge_flip_reclaim: arm side; flat underwater opposite only."""
        n_free = int(getattr(self.cfg, "hedge_flip_free_slots", 0) or 0)
        if n_free <= 0:
            return
        want_s = "long" if str(want).lower() == "long" else "short"
        prev = str(self.state.hedge_flow_side or "").lower()
        if not prev:
            self.state.hedge_flow_side = want_s
            return
        if prev == want_s:
            return
        opp = "short" if want_s == "long" else "long"
        free = max(0, int(self.cfg.max_slots) - len(self.state.open_legs))
        need = max(0, n_free - free)
        if need <= 0:
            self.state.hedge_flow_side = want_s
            return
        losers: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            if self._leg_side(leg) != opp:
                continue
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            last = self._closed_1m_close(inst)
            if entry <= 0 or last <= 0:
                continue
            ret = (last / entry - 1.0) if opp == "long" else (entry - last) / entry
            if ret >= 0:
                continue
            losers.append(leg)
        losers.sort(key=lambda x: float(x.get("opened_ts") or 0))
        if losers[:need]:
            n = self._flatten_legs(losers[:need], "hedge_flip_flat")
            log.warning("hedge_flip_flat want=%s closed=%s", want_s, n)
        self.state.hedge_flow_side = want_s

    def _flatten_flow_side_mismatch(self, want: str) -> int:
        """Close open_legs on the opposite side of day_flow (BT never holds them).

        Recovers live anytime bug that opened shorts while hedge_flow_side=long.
        Skips funding-hedge bookkeeping (separate from open_legs).
        """
        want_s = "long" if str(want).lower() == "long" else "short"
        if want_s not in {"long", "short"}:
            return 0
        opp = "short" if want_s == "long" else "long"
        bad = [leg for leg in list(self.state.open_legs) if self._leg_side(leg) == opp]
        if not bad:
            return 0
        n = self._flatten_legs(bad, "side_mismatch_flat")
        log.warning(
            "side_mismatch_flat want=%s closed=%s insts=%s",
            want_s,
            n,
            [str(x.get("inst_id") or "") for x in bad],
        )
        return int(n or 0)

    def _day_flow_jobs(self, day_str: str) -> list[tuple[str, int]]:
        """Prior-day flip OR hedge_day_open (BJ day-open → now, sticky)."""
        if not self._day_flow_on():
            return []
        mode = str(self.cfg.day_flow_mode or "off").strip().lower()
        n = max(1, int(self.cfg.max_slots))
        thr = float(self.cfg.day_flow_btc_thr or 0)
        if mode in {"hedge_day_open", "hedge_day_open_prior"}:
            if str(self.state.hedge_flow_day or "") != day_str:
                self.state.hedge_flow_day = day_str
                self.state.hedge_flow_side = ""
                self.state.day_regime_tight = False
            btc_r, eth_r, sol_r = self._majors_day_rets(day_str)
            thr_l = thr
            thr_s = float(getattr(self.cfg, "day_flow_btc_thr_short", 0) or 0) or thr_l
            side = str(self.state.hedge_flow_side or "").lower()
            if majors_thr_long(btc_r, eth_r, thr_l, sol_ret=sol_r):
                side = "long"
            elif majors_thr_short(btc_r, eth_r, thr_s, sol_ret=sol_r):
                side = "short"
            elif mode == "hedge_day_open_prior":
                try:
                    self._refresh_trend_closes(light=True)
                except Exception:
                    pass
                prior = btc_prior_day_ret(self._trend_closes or [], day_str)
                side = "long" if prior is not None and float(prior) > thr_l else "short"
            elif not side:
                side = "short"  # A-stack default: S0 short
            # BT: maybe_hedge_flip_reclaim only (underwater losers); no full
            # side_mismatch_flat of all opposite legs (old-path parity).
            if int(getattr(self.cfg, "hedge_flip_free_slots", 0) or 0) > 0:
                try:
                    self._maybe_hedge_flip_reclaim(side)
                except Exception as e:
                    log.warning("hedge flip: %s", e)
            self.state.hedge_flow_side = side
            log.info(
                "hedge_day_open day=%s side=%s btc=%s eth=%s sol=%s thr_l=%.4f thr_s=%.4f ref=both",
                day_str,
                side,
                f"{btc_r:.4f}" if btc_r is not None else "na",
                f"{eth_r:.4f}" if eth_r is not None else "na",
                f"{sol_r:.4f}" if sol_r is not None else "na",
                thr_l,
                thr_s,
            )
            return [(side, n)]
        # legacy prior-day modes
        try:
            self._refresh_trend_closes(light=True)
        except Exception as e:
            log.warning("day_flow trend closes: %s", e)
        ret = btc_prior_day_ret(self._trend_closes or [], day_str)
        jobs = day_flow_side_jobs(
            mode,
            btc_ret=ret,
            thr=thr,
            max_slots=n,
        )
        log.info(
            "day_flow mode=%s btc_prior=%.4f thr=%.4f jobs=%s",
            mode,
            float(ret) if ret is not None else float("nan"),
            thr,
            jobs,
        )
        return jobs

    def _shorts_board_cool_blocked(self, day_str: str) -> bool:
        if not bool(getattr(self.cfg, "short_sl_board_cool_bj_day", False)):
            return False
        return str(self.state.short_sl_board_cool_day or "") == day_str

    def _major_flat_short_cool_blocked(self) -> bool:
        until = float(self.state.major_flat_short_cool_until or 0)
        return until > time.time()

    def _tight_block_entries(self) -> bool:
        if not bool(getattr(self.cfg, "day_regime_tight_block_entry", False)):
            return False
        if not bool(getattr(self.cfg, "day_pnl_regime", False)):
            return False
        self._day_is_loose()  # refresh sticky
        return bool(self.state.day_regime_tight)

    def _inst_ret_lookback(
        self, inst: str, win_h: float, *, asof_ms: int | None = None
    ) -> float | None:
        """Causal raw ret over last win_h hours (BT: 1H open at floor(t−win) → closed 1m).

        ``asof_ms``: evaluate as of that clock (thin prep uses upcoming hour open).
        """
        wh = float(win_h or 0)
        if wh <= 0:
            return None
        now_ms = int(asof_ms) if asof_ms is not None else int(time.time() * 1000)
        then_ms = now_ms - int(round(wh * 3600_000))
        # Align to 1H bar open like BT maps[hour_then]
        hour_then = (then_ms // 3600_000) * 3600_000
        try:
            # Hour-open / thin-pre: disk only. Tip HTTP here is what stalled :00.
            rows = self._load_1h_rows_tip(
                inst,
                need_ts=int(hour_then),
                allow_tip=asof_ms is None,
            )
        except Exception:
            return None
        px0 = 0.0
        best_abs = None
        for r in rows or []:
            try:
                ts = int(float(r[0]))
                o = float(r[1])
            except Exception:
                continue
            if o <= 0:
                continue
            # Prefer exact hour open; else nearest bar at/before hour_then
            if ts == int(hour_then):
                px0 = o
                break
            if ts <= int(hour_then):
                d = int(hour_then) - ts
                if best_abs is None or d < best_abs:
                    best_abs = d
                    px0 = o
        if px0 <= 0:
            return None
        if asof_ms is not None:
            px1 = self._1m_close_at_or_before(inst, int(asof_ms))
        else:
            px1 = self._closed_1m_close(inst)
        if px1 <= 0:
            return None
        return float(px1) / float(px0) - 1.0

    def _majors_ret_lookback(
        self, win_h: float, *, asof_ms: int | None = None
    ) -> float | None:
        b = self._inst_ret_lookback("BTC-USDT-SWAP", win_h, asof_ms=asof_ms)
        e = self._inst_ret_lookback("ETH-USDT-SWAP", win_h, asof_ms=asof_ms)
        s = self._inst_ret_lookback("SOL-USDT-SWAP", win_h, asof_ms=asof_ms)
        return majors_composite_ret(b, e, sol_ret=s)

    def _process_div_exit(self) -> int:
        thr = float(getattr(self.cfg, "div_exit_thr", 0) or 0)
        if thr <= 0 or not self.state.open_legs:
            return 0
        if (
            bool(getattr(self.cfg, "day_pnl_regime", False))
            and self._day_is_loose()
            and not bool(getattr(self.cfg, "div_keep_when_loose", False))
        ):
            return 0
        win_h = float(getattr(self.cfg, "div_lookback_h", 0) or 0)
        min_hold = float(getattr(self.cfg, "div_exit_min_hold_sec", 0) or 0)
        min_btc = float(getattr(self.cfg, "div_exit_min_btc", 0) or 0)
        keep_profit = bool(getattr(self.cfg, "div_exit_keep_profit", True))
        now = time.time()
        minute = int(now * 1000) // 60_000
        if int(getattr(self, "_div_exit_minute", -1) or -1) == minute:
            return 0
        to_flat: list[dict[str, Any]] = []
        maj = self._majors_ret_lookback(win_h) if win_h > 0 else None
        if maj is None:
            return 0
        self._div_exit_minute = minute
        for leg in list(self.state.open_legs):
            if now - float(leg.get("opened_ts") or 0) < min_hold:
                continue
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            coin = self._inst_ret_lookback(inst, win_h) if win_h > 0 else None
            if coin is None:
                continue
            if min_btc > 0:
                if side == "long" and float(maj) < min_btc:
                    continue
                if side != "long" and float(maj) > -min_btc:
                    continue
            entry = float(leg.get("entry") or 0)
            last = self._closed_1m_close(inst)
            if entry <= 0 or last <= 0:
                continue
            leg_ret = (last / entry - 1.0) if side == "long" else (entry - last) / entry
            if keep_profit and leg_ret >= 0:
                continue
            side_sign = 1.0 if side == "long" else -1.0
            edge = side_sign * (float(coin) - float(maj))
            if edge >= -thr:
                continue
            to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "div_exit")
        if n:
            log.warning("div_exit closed=%s", n)
        return n

    def _div_entry_warm_for_hour(
        self,
        hour_ts: int,
        extra: list[str] | None = None,
        *,
        mark_ready: bool = True,
        force: bool = False,
    ) -> None:
        """Prefetch 1m/1H tips for div_entry before picks are known.

        T−6m may prime disk with ``mark_ready=False``. The late first-div pass
        (just before :00 fire) should ``force=True`` so tips are near-hour.

        User 2026-10-10: once the late pre-hour warm/filter is done, **never**
        re-warm after :00 — filter must use those tips.
        """
        hour_ts = int(hour_ts)
        max_lead = float(getattr(self.cfg, "div_entry_max_lead", 0) or 0)
        entry_thr = float(getattr(self.cfg, "div_entry_thr", 0) or 0)
        if max_lead <= 0 and entry_thr <= 0:
            if mark_ready:
                with self._div_warm_lock:
                    self._div_warm_ready_ts = hour_ts
            return
        with self._div_warm_lock:
            if (
                not force
                and int(self._div_warm_ready_ts or 0) == hour_ts
            ):
                return
        # Past hour open: do not start a second HTTP warm (23:00 took +101s).
        try:
            now_ms = int(time.time() * 1000)
        except Exception:
            now_ms = 0
        if now_ms >= hour_ts:
            log.info(
                "BOARD div_entry warm skip post-hour hour_ts=%s (use pre-hour tips)",
                hour_ts,
            )
            return
        # Late pass: drop per-(inst,minute) cache so stale T−6m primes refresh.
        if force:
            try:
                cache = getattr(self, "_1m_close_at_cache", None)
                if isinstance(cache, dict):
                    for k in list(cache.keys()):
                        if isinstance(k, tuple) and k and k[0] in (
                            set(extra or [])
                            | {
                                "BTC-USDT-SWAP",
                                "ETH-USDT-SWAP",
                                "SOL-USDT-SWAP",
                            }
                        ):
                            cache.pop(k, None)
            except Exception:
                pass
        warm = ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"]
        seen = set(warm)
        for raw in extra or []:
            inst = str(raw or "")
            if inst and inst not in seen:
                seen.add(inst)
                warm.append(inst)
        t0 = time.time()
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _warm_one(inst: str) -> None:
            try:
                self._prime_1m_tip(inst, int(hour_ts))
            except Exception:
                pass
            try:
                win_h = float(getattr(self.cfg, "div_lookback_h", 0) or 0) or 2.0
                then_ms = int(hour_ts) - int(round(win_h * 3600_000))
                hour_then = (then_ms // 3600_000) * 3600_000
                self._load_1h_rows_tip(inst, need_ts=int(hour_then), allow_tip=True)
            except Exception:
                pass

        workers = min(8, max(1, len(warm)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_warm_one, i) for i in warm]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception:
                    pass
        if mark_ready:
            with self._div_warm_lock:
                self._div_warm_ready_ts = hour_ts
        log.info(
            "BOARD div_entry warm hour_ts=%s n=%d sec=%.2f mark_ready=%s force=%s",
            hour_ts,
            len(warm),
            time.time() - t0,
            int(bool(mark_ready)),
            int(bool(force)),
        )

    def _kick_div_entry_prestage_delayed(
        self,
        hour_ts: int,
        payload: dict[str, Any] | None,
        *,
        delay_sec: float = 0.0,
    ) -> None:
        """First div_entry_pre: finish before t59 names (one shot / hour).

        Lead = ``board_div_entry_lead_sec()`` before t59 (HH:59:59). Default 50s
        = hist max filter ~30s + 20s risk. Stage must already be complete.
        """
        hour_ts = int(hour_ts)
        with self._div_entry_first_lock:
            if hour_ts in self._div_entry_prestage_kicked:
                return
            self._div_entry_prestage_kicked.add(hour_ts)

        def _run() -> None:
            try:
                try:
                    self._warm_bj_day_opens()
                except Exception as e:
                    log.warning("div prestage day open warm: %s", e)
                now = time.time() + float(delay_sec)
                hour_s = float(hour_ts) / 1000.0
                t59_s = hour_s - 1.0
                lead = float(board_div_entry_lead_sec())
                # Wait until t59−lead for fresher tips; if already past, start NOW
                # (do not clamp to t59−5 — that delayed late stages and overran).
                aim_start = t59_s - lead
                start_at = aim_start if now < aim_start else now
                if start_at > time.time():
                    log.info(
                        "BOARD div_entry prestage wait hour_ts=%s wait=%.1fs "
                        "(lead=%.0fs before t59)",
                        hour_ts,
                        start_at - time.time(),
                        lead,
                    )
                    while time.time() < start_at:
                        left = start_at - time.time()
                        if left <= 0:
                            break
                        if self._hour_end_stop.wait(min(0.2, left)):
                            return
                left_t59 = t59_s - time.time()
                if left_t59 < lead:
                    log.warning(
                        "BOARD div_entry prestage RISK hour_ts=%s left_t59=%.1fs "
                        "< lead=%.0fs (stage late? may miss t59)",
                        hour_ts,
                        left_t59,
                        lead,
                    )
                if time.time() * 1000.0 >= float(hour_ts):
                    log.info(
                        "BOARD div_entry prestage skip past-hour hour_ts=%s",
                        hour_ts,
                    )
                    return
                try:
                    self._warm_entry_loose_snap(int(hour_ts))
                except Exception as e:
                    log.warning("loose day snap: %s", e)
                self._div_entry_prestage_from_stage(hour_ts, payload)
            except Exception as e:
                log.warning("div_entry prestage delayed hour_ts=%s: %s", hour_ts, e)

        threading.Thread(
            target=_run,
            name=f"board-div-prestage-{hour_ts}",
            daemon=True,
        ).start()

    def _first_div_entry_ready(self, hour_ts: int) -> bool:
        with self._div_entry_first_lock:
            fr = self._div_entry_first.get(int(hour_ts)) or {}
        return bool(fr.get("div_entry_pre"))

    def _div_entry_ignore_loose(self, hour_ts: int) -> bool:
        """BJ hour 0 only: t59 is still the previous day, so yesterday's loose flag must not turn the filter off.

        BT at 00:00 resets the sticky flag and the new day-open return is ~0, so the filter stays on.
        """
        try:
            hour = datetime.fromtimestamp(int(hour_ts) / 1000.0, tz=BJ).hour
        except Exception:
            return False
        return int(hour) == 0

    def _div_entry_loose_bypass(self, hour_ts: int = 0) -> bool:
        """BT try_enter: loose day turns the entry div filter off.

        Uses the :59 snapshot. Does not pull a new 1m close after the hour.
        """
        if not bool(getattr(self.cfg, "day_pnl_regime", False)):
            return False
        if bool(getattr(self.cfg, "div_keep_when_loose", False)):
            return False
        anchor = str(getattr(self.cfg, "day_regime_anchor", "") or "majors_align")
        if anchor != "majors_align":
            return not bool(self.state.day_regime_tight)
        snap = getattr(self, "_entry_loose_snap", None)
        if not isinstance(snap, dict) or int(snap.get("hour_ts") or 0) != int(hour_ts):
            log.info("loose day snap miss hour_ts=%s", int(hour_ts))
            return bool(self._day_is_loose())
        thr = float(getattr(self.cfg, "day_regime_red_thr", 0) or 0)
        if thr <= 0:
            thr = float(self.cfg.day_flow_btc_thr or 0.005)
        recover = float(getattr(self.cfg, "day_regime_recover_thr", 0) or 0)
        if recover <= 0:
            recover = max(0.5 * thr, 0.002)
        btc_r, eth_r, sol_r = snap.get("rets") or (None, None, None)
        side = str(self.state.hedge_flow_side or "").lower()
        return self._loose_side_confirm(side, btc_r, eth_r, sol_r, thr, recover)

    def _apply_first_div_entry_jobs(
        self, jobs: list, hour_ts: int
    ) -> tuple[list, list[str]] | None:
        """t59 jobs × first div (earlier K). None = no first pack yet.

        Known skip/kept keys reused; t59-only new names still div-checked at
        the same asof (tips already warm — no second HTTP warm path).
        Loose day (not hour 0): drop none of these names. The first pack was
        computed with the filter forced on.
        """
        hour_ts = int(hour_ts)
        with self._div_entry_first_lock:
            first = dict(self._div_entry_first.get(hour_ts) or {})
        if not first or not bool(first.get("div_entry_pre")):
            return None
        if not self._div_entry_ignore_loose(hour_ts) and self._div_entry_loose_bypass(
            hour_ts
        ):
            log.info(
                "div_entry loose bypass hour_ts=%s kept=%d",
                hour_ts,
                sum(len(sp or []) for _s, _c, sp in (jobs or [])),
            )
            return list(jobs or []), []
        skip_keys = {str(x) for x in (first.get("div_entry_skip") or []) if x}
        kept_keys = {str(x) for x in (first.get("kept_keys") or []) if x}
        out: list = []
        reused_skip: list[str] = []
        for side, cap, side_picks in jobs or []:
            kept: list = []
            s = str(side)
            for row in side_picks or []:
                inst = str(row[0] if row else "")
                if not inst:
                    continue
                key = f"{s}|{inst}"
                if key in skip_keys:
                    reused_skip.append(key)
                    continue
                if key in kept_keys:
                    kept.append(row)
                    continue
                # New at t59 — still apply div at hour asof (earlier-K tips).
                # Hours 1–23 honor the loose-day bypass; hour 0 keeps the filter on.
                try:
                    blocked = self._div_entry_blocked(
                        inst,
                        s,
                        asof_ms=hour_ts,
                        skip_loose=self._div_entry_ignore_loose(hour_ts),
                    )
                except Exception:
                    blocked = False
                if blocked:
                    reused_skip.append(key)
                    continue
                kept.append(row)
            if kept:
                out.append((s, int(cap), kept))
        return out, reused_skip

    def _div_entry_prestage_from_stage(
        self, hour_ts: int, payload: dict[str, Any] | None
    ) -> None:
        """Delayed after stage: warm tips + first div_entry_pre pack.

        Entry pick jobs still rebuild from t59 opens; only the div skip list
        is reused at boundary (user 2026-10-11).
        """
        if not self._thin_pre_on() or not isinstance(payload, dict):
            return
        hour_ts = int(hour_ts)
        try:
            dt = datetime.fromtimestamp(hour_ts / 1000.0, tz=BJ)
        except Exception:
            return
        if not self._bj01_entry_hour(dt.hour):
            return
        names = [str(k) for k in (payload.get("o_nh") or {})]
        t0 = time.time()
        # Tips primed at preload. This pass is filter-only (hist ~30s) so it
        # can finish before t59; 1m stale>90s refreshes inside lookback.
        with self._div_warm_lock:
            self._div_warm_ready_ts = hour_ts
        # Provisional opens from form_close / sticky last (not t59). Do not
        # preinstall freeze — write-once must stay for boundary rank.
        try:
            ticker_last: dict[str, float] = {}
            try:
                ticker_last = {
                    str(k): float(v)
                    for k, v in dict(getattr(self, "_px_last", None) or {}).items()
                    if float(v or 0) > 0
                }
            except Exception:
                ticker_last = {}
            form_c = dict(payload.get("form_close") or {})
            for inst, c in form_c.items():
                try:
                    cf = float(c)
                except Exception:
                    continue
                if cf > 0 and inst not in ticker_last:
                    ticker_last[str(inst)] = cf
            min_vol = float(self.cfg.min_vol or 2e6)
            liquid_n = max(12, int(self.cfg.deny_universe_n or 250))
            built = self._rank_from_hour_stage(
                payload,
                ticker_last,
                hour_ts=hour_ts,
                liquid_n=liquid_n,
                min_vol=min_vol,
            )
            if not _1h_rank_usable(built):
                log.info(
                    "BOARD div_entry prestage hour_ts=%s rank unusable sec=%.2f",
                    hour_ts,
                    time.time() - t0,
                )
                return
            # Skip if t59 already packed this hour.
            with self._thin_lock:
                pre = self._thin_pre
                if (
                    isinstance(pre, dict)
                    and int(pre.get("hour_ts") or 0) == hour_ts
                    and str(pre.get("src") or "") in {"t59", "h00"}
                ):
                    return
            self._pool_mem_only = int(self._pool_mem_only) + 1
            self._pool_mem_miss = 0
            try:
                jobs, skip = self._bj01_build_pick_jobs(
                    built, from_precompute=True, account_blind=True
                )
            finally:
                self._pool_mem_only = max(0, int(self._pool_mem_only) - 1)
            # Cache only. t59 rebuilds names and drops this list when the day is loose.
            j2, dskip = self._div_entry_filter_jobs(
                jobs, asof_ms=int(hour_ts), skip_loose=True
            )
            sk = skip
            if not j2 and not sk:
                sk = "bj01_div_entry_empty"
            n_kept = sum(len(sp or []) for _s, _c, sp in (j2 or []))
            rets = dict(built.get("rets") or {})
            packed = {
                "hour_ts": hour_ts,
                "src": "stage_pre",
                "blind": True,
                "legs": (),
                "sig": _freeze_rets_sig(rets),
                "n_rets": len(rets),
                "jobs": j2,
                "skip": sk,
                "n_kept": n_kept,
                "div_entry_pre": True,
                "div_entry_asof": int(hour_ts),
                "div_entry_skip": list(dskip),
            }
            with self._thin_lock:
                pre2 = self._thin_pre
                if (
                    isinstance(pre2, dict)
                    and int(pre2.get("hour_ts") or 0) == hour_ts
                    and str(pre2.get("src") or "") in {"t59", "h00"}
                ):
                    return
                self._thin_pre = packed
            kept_keys: list[str] = []
            for _s, _c, sp in j2 or []:
                for row in sp or []:
                    inst = str(row[0] if row else "")
                    if inst:
                        kept_keys.append(f"{_s}|{inst}")
            with self._div_entry_first_lock:
                self._div_entry_first[int(hour_ts)] = {
                    "div_entry_pre": True,
                    "div_entry_skip": list(dskip),
                    "kept_keys": kept_keys,
                    "n_kept": n_kept,
                    "src": "stage_pre",
                }
            log.info(
                "BOARD div_entry prestage hour_ts=%s kept=%d n_rets=%d sec=%.2f "
                "(first_saved)",
                hour_ts,
                n_kept,
                len(rets),
                time.time() - t0,
            )
        except Exception as e:
            log.warning("div_entry prestage hour_ts=%s: %s", hour_ts, e)

    def _div_entry_blocked(
        self,
        inst: str,
        side: str,
        *,
        asof_ms: int | None = None,
        skip_loose: bool = False,
    ) -> bool:
        """Skip chase/lag entries vs majors (BT ``div_entry_*`` parity).

        Loose/green day with ``div_keep_when_loose=False``: divx entry filter
        off (same as BT + ``_process_div_exit``), so winners can run.

        ``skip_loose=True`` only for the BJ hour-0 pack and the pre-t59 first
        pass (that pass is a cache; t59 drops it when the day is loose).
        """
        max_lead = float(getattr(self.cfg, "div_entry_max_lead", 0) or 0)
        entry_thr = float(getattr(self.cfg, "div_entry_thr", 0) or 0)
        if max_lead <= 0 and entry_thr <= 0:
            return False
        # BT: skip div_entry when day_pnl_regime + loose + not keep_when_loose
        if (
            not skip_loose
            and bool(getattr(self.cfg, "day_pnl_regime", False))
            and self._day_is_loose()
            and not bool(getattr(self.cfg, "div_keep_when_loose", False))
        ):
            return False
        win_h = float(getattr(self.cfg, "div_lookback_h", 0) or 0) or 2.0
        maj = self._majors_ret_lookback(win_h, asof_ms=asof_ms)
        coin = self._inst_ret_lookback(inst, win_h, asof_ms=asof_ms)
        if maj is None or coin is None:
            return False
        # BT only arms lag/chase when majors moved with trade side (div_exit_min_btc)
        min_btc = float(getattr(self.cfg, "div_exit_min_btc", 0) or 0)
        if min_btc > 0:
            if side == "long" and float(maj) < min_btc:
                return False
            if side == "short" and float(maj) > -min_btc:
                return False
        side_sign = 1.0 if side == "long" else -1.0
        edge = side_sign * (float(coin) - float(maj))
        if max_lead > 0 and edge > max_lead:
            return True
        if entry_thr > 0 and edge < -entry_thr:
            return True
        return False

    def _div_entry_filter_jobs(
        self,
        jobs: list,
        *,
        asof_ms: int,
        skip_loose: bool = True,
    ) -> tuple[list, list[str]]:
        """Apply div_entry to bj01 jobs. Returns (jobs, skipped ``side|inst`` keys)."""
        max_lead = float(getattr(self.cfg, "div_entry_max_lead", 0) or 0)
        entry_thr = float(getattr(self.cfg, "div_entry_thr", 0) or 0)
        if max_lead <= 0 and entry_thr <= 0:
            return list(jobs or []), []
        insts: list[str] = []
        for _side, _cap, side_picks in jobs or []:
            for row in side_picks or []:
                inst = str(row[0] if row else "")
                if inst and inst not in insts:
                    insts.append(inst)
        # Prefetch only before hour open; after :00 use pre-hour tips as-is.
        try:
            self._div_entry_warm_for_hour(int(asof_ms), insts)
        except Exception:
            pass
        out: list = []
        skipped: list[str] = []
        for side, cap, side_picks in jobs or []:
            kept: list = []
            filt_side = self._bj01_filter_side(str(side))
            for row in side_picks or []:
                inst = str(row[0] if row else "")
                if not inst:
                    continue
                if self._div_entry_blocked(
                    inst,
                    filt_side,
                    asof_ms=int(asof_ms),
                    skip_loose=bool(skip_loose),
                ):
                    skipped.append(f"{side}|{inst}")
                    continue
                kept.append(row)
            if kept:
                out.append((str(side), int(cap), kept))
        return out, skipped

    def _thin_div_entry_ready(
        self, hour_ts: int, board: dict[str, Any] | None = None
    ) -> bool:
        """True only when thin_pre jobs for this hour were div-filtered and still match board.

        ``stage_pre`` is tip-warm only — not ready for entry (needs t59/h00 pack).
        """
        pre = self._thin_pre if isinstance(self._thin_pre, dict) else None
        if not pre:
            return False
        if int(pre.get("hour_ts") or 0) != int(hour_ts):
            return False
        if str(pre.get("src") or "") not in {"t59", "h00"}:
            return False
        if not bool(pre.get("div_entry_pre")):
            return False
        if board is not None:
            live_sig = _freeze_rets_sig((board or {}).get("rets") or {})
            if not live_sig or live_sig != tuple(pre.get("sig") or ()):
                return False
        return True

    def _structure_pending(
        self, pending: list[tuple[str, float, float, str]]
    ) -> list[tuple[str, float, float, str]]:
        """wave_probe / defer_board_head / max_new_per_poll / max_new_at_open."""
        wave = bool(getattr(self.cfg, "wave_probe", False))
        cap = int(getattr(self.cfg, "max_new_per_poll", 0) or 0)
        open_cap = int(getattr(self.cfg, "max_new_at_open", 0) or 0)
        defer = bool(getattr(self.cfg, "defer_board_head", False))
        if not wave and cap <= 0 and open_cap <= 0 and not defer:
            return pending
        out = list(pending)
        if open_cap > 0:
            hour_key, _ = _bj_hour_open_ms()
            if str(getattr(self.state, "open_batch_hour", "") or "") != hour_key:
                if len(out) > open_cap:
                    log.info(
                        "hour-open cap new=%s -> %s hour=%s",
                        len(out),
                        open_cap,
                        hour_key,
                    )
                    out = out[:open_cap]
                self.state.open_batch_hour = hour_key
        if defer and int(getattr(self.cfg, "skip_board_head", 0) or 0) < 1:
            seen: set[str] = set()
            kept_d: list[tuple[str, float, float, str]] = []
            for item in out:
                side = str(item[3] or "short")
                if side in seen:
                    kept_d.append(item)
                    continue
                seen.add(side)
                green = False
                for leg in self.state.open_legs:
                    if self._leg_side(leg) != side:
                        continue
                    entry = float(leg.get("entry") or 0)
                    last = self._closed_1m_close(str(leg.get("inst_id") or ""))
                    if entry <= 0 or last <= 0:
                        continue
                    ret = (
                        (last / entry - 1.0)
                        if side == "long"
                        else (entry - last) / entry
                    )
                    if ret >= 0:
                        green = True
                        break
                if not green:
                    continue
                kept_d.append(item)
            out = kept_d
        if wave:
            hour = int(time.time()) // 3600
            blocked = dict(self.state.wave_probe_block_hour or {})
            kept: list[tuple[str, float, float, str]] = []
            opened_side: set[str] = set()
            for item in out:
                side = str(item[3] or "short")
                if int(blocked.get(side) or -1) == hour:
                    continue
                same = [x for x in self.state.open_legs if self._leg_side(x) == side]
                if same:
                    green = False
                    for leg in same:
                        entry = float(leg.get("entry") or 0)
                        last = self._closed_1m_close(str(leg.get("inst_id") or ""))
                        if entry <= 0 or last <= 0:
                            continue
                        ret = (
                            (last / entry - 1.0)
                            if side == "long"
                            else (entry - last) / entry
                        )
                        if ret >= 0:
                            green = True
                            break
                    if not green:
                        continue
                elif side in opened_side:
                    continue
                else:
                    opened_side.add(side)
                kept.append(item)
            out = kept
        if cap > 0:
            out = out[:cap]
        return out

    def _flatten_day_sl_losers(self, side: str, reason: str = "day_sl_flat") -> int:
        """BT daily_sl_flat: same-side underwater legs only, once when day SL hits cap."""
        want = "long" if str(side or "").lower() == "long" else "short"
        losers: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            if self._leg_side(leg) != want:
                continue
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            last = self._closed_1m_close(inst)
            if entry <= 0 or last <= 0:
                continue
            ret = (last / entry - 1.0) if want == "long" else (entry - last) / entry
            if ret < 0:
                losers.append(leg)
        if not losers:
            return 0
        return self._flatten_legs(losers, reason)

    def _flatten_loss_legs_bj_open(self) -> int:
        """BJ day roll: flatten only underwater legs."""
        losers: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            last = self._closed_1m_close(inst)
            if entry <= 0 or last <= 0:
                continue
            side = self._leg_side(leg)
            ret = (last / entry - 1.0) if side == "long" else (entry - last) / entry
            if ret < 0:
                losers.append(leg)
        if not losers:
            return 0
        return self._flatten_legs(losers, "bj_open_flat_loss")

    def _clear_bj_carry(self) -> None:
        self.state.bj_carry_day = ""
        self.state.bj_carry_hour_ms = 0
        self.state.bj_carry_insts = []

    def _arm_bj_carry_1h(self, day_key: str, now: datetime) -> None:
        """Arm overnight legs for first-BJ-hour O→C review (no immediate flat)."""
        if now.tzinfo is None:
            now = now.replace(tzinfo=BJ)
        else:
            now = now.astimezone(BJ)
        day_open = now.replace(hour=0, minute=0, second=0, microsecond=0)
        hour_ms = int(day_open.timestamp() * 1000)
        insts = sorted(
            {
                str(leg.get("inst_id") or "").strip()
                for leg in list(self.state.open_legs)
                if str(leg.get("inst_id") or "").strip()
            }
        )
        self.state.bj_carry_day = str(day_key)
        self.state.bj_carry_hour_ms = int(hour_ms)
        self.state.bj_carry_insts = list(insts)
        log.warning(
            "BJ carry_1h ARM day=%s hour_ms=%s n=%s insts=%s",
            day_key,
            hour_ms,
            len(insts),
            ",".join(insts[:12]) + ("…" if len(insts) > 12 else ""),
        )

    def _1h_oc_at(self, inst: str, hour_ms: int) -> tuple[float, float] | None:
        """Return (open, close) for the 1H bar starting at hour_ms, or None."""
        want = int(hour_ms)
        rows = self._load_1h_rows_tip(inst, need_ts=want, allow_tip=True)
        for r in rows or []:
            try:
                if int(float(r[0])) != want:
                    continue
                o = float(r[1])
                c = float(r[4])
                if o > 0 and c > 0:
                    return o, c
            except Exception:
                continue
        return None

    def _maybe_eval_bj_carry_1h(self, now: datetime) -> int:
        """At first BJ 1H close: flatten carry legs whose close is not better than open.

        Long better = close > open; short better = close < open; tie → flatten.
        """
        if not bool(getattr(self.cfg, "flat_bj_carry_1h", False)):
            return 0
        insts = [str(x) for x in list(self.state.bj_carry_insts or []) if str(x or "").strip()]
        hour_ms = int(self.state.bj_carry_hour_ms or 0)
        if not insts or hour_ms <= 0:
            return 0
        if now.tzinfo is None:
            now = now.replace(tzinfo=BJ)
        else:
            now = now.astimezone(BJ)
        now_ms = int(now.timestamp() * 1000)
        # Bar closes at hour_ms + 1H; do not evaluate while still forming.
        if now_ms < hour_ms + HOUR_MS:
            return 0
        armed = set(insts)
        to_flat: list[dict[str, Any]] = []
        kept: list[str] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "").strip()
            if inst not in armed:
                continue
            oc = self._1h_oc_at(inst, hour_ms)
            if oc is None:
                log.warning("BJ carry_1h skip missing 1H O/C inst=%s hour_ms=%s", inst, hour_ms)
                kept.append(inst)
                continue
            o, c = oc
            side = self._leg_side(leg)
            better = (c > o) if side == "long" else (c < o)
            if better:
                kept.append(inst)
                log.info(
                    "BJ carry_1h KEEP %s side=%s o=%.6g c=%.6g",
                    inst,
                    side,
                    o,
                    c,
                )
            else:
                to_flat.append(leg)
                log.warning(
                    "BJ carry_1h FLAT %s side=%s o=%.6g c=%.6g (not better)",
                    inst,
                    side,
                    o,
                    c,
                )
        n = 0
        if to_flat:
            n = self._flatten_legs(to_flat, "bj_carry_1h_flat")
            log.warning(
                "BJ carry_1h eval closed=%s kept=%s hour_ms=%s",
                n,
                len(kept),
                hour_ms,
            )
        self._clear_bj_carry()
        return n

    def _majors_up_day_open(self, day_str: str) -> bool:
        """BT majors_up_now: reclaim → thr=skip_major_up (often 0); mode=skip_major_mode.

        Does NOT use majors_ref or major_flat_min_btc for up-detect.
        mfb only gates flat-shorts (see ``_maybe_flat_shorts_major_up``).
        """
        thr = float(getattr(self.cfg, "skip_major_up", 0) or 0)
        reclaim = bool(getattr(self.cfg, "major_reclaim_day_open", False))
        if reclaim:
            # BT: ret > thr (thr may be 0 → any print above day open)
            pass
        elif thr <= 0:
            return False
        btc_r, eth_r, sol_r = self._majors_day_rets(day_str)
        mode = str(getattr(self.cfg, "skip_major_mode", "both") or "both").strip().lower()
        if mode == "btc":
            return btc_r is not None and float(btc_r) > thr
        if mode == "eth":
            return eth_r is not None and float(eth_r) > thr
        if mode == "sol":
            return sol_r is not None and float(sol_r) > thr
        if mode == "either":
            return (
                (btc_r is not None and float(btc_r) > thr)
                or (eth_r is not None and float(eth_r) > thr)
                or (sol_r is not None and float(sol_r) > thr)
            )
        # both (default): BTC&ETH（reclaim 闸仍双确认；侧向 thr 固定 both=≥2/3）
        return (
            btc_r is not None
            and eth_r is not None
            and float(btc_r) > thr
            and float(eth_r) > thr
        )

    def _major_flat_would_fetch(self, day_str: str) -> bool:
        """True when flat-short still needs a majors 1m read.

        No short legs and no sticky day-block to set → the read cannot change
        the order. Callers skip it on the hour-open path.
        """
        if not bool(getattr(self.cfg, "flat_short_on_major_up", False)):
            return False
        if (
            bool(getattr(self.cfg, "major_up_short_gainers", False))
            and str(self.state.day_up_freeze_day or "") == day_str
        ):
            return False
        if bool(getattr(self.cfg, "major_flat_only_if_flow_long", False)):
            if str(self.state.hedge_flow_side or "").lower() == "short":
                return False
        shorts = [
            leg
            for leg in list(self.state.open_legs)
            if self._leg_side(leg) == "short"
        ]
        sticky = bool(getattr(self.cfg, "major_up_sticky_day", False))
        if shorts:
            return True
        if sticky and str(self.state.major_block_day or "") != day_str:
            return True
        return False

    def prepare_major_flat_before_hour(self, hour_open: datetime) -> None:
        """Decide flat-short before the hour, from the last already-closed 1m.

        This is the only wash. Later polls do not flatten shorts again.
        """
        if hour_open.tzinfo is None:
            hour_open = hour_open.replace(tzinfo=BJ)
        else:
            hour_open = hour_open.astimezone(BJ)
        hour_open = hour_open.replace(minute=0, second=0, microsecond=0)
        day = hour_open.strftime("%Y-%m-%d")
        hour_ts = int(hour_open.timestamp() * 1000)
        prev = self._major_flat_prepared
        if isinstance(prev, dict) and int(prev.get("hour_ts") or 0) == hour_ts:
            return
        if not self._major_flat_would_fetch(day):
            self._major_flat_prepared = {
                "hour_ts": hour_ts,
                "day": day,
                "skip": True,
            }
            return
        self._major_flat_preparing_hour = hour_ts
        self._major_flat_prepare_done.clear()
        t0 = time.time()
        try:
            up = bool(self._majors_up_day_open(day))
            btc_r, eth_r, sol_r = self._majors_day_rets(day)
            bar = self._closed_1m_bar("BTC-USDT-SWAP")
            n_short = sum(
                1
                for leg in list(self.state.open_legs)
                if self._leg_side(leg) == "short"
            )
            self._major_flat_prepared = {
                "hour_ts": hour_ts,
                "day": day,
                "skip": False,
                "up": up,
                "btc_r": btc_r,
                "eth_r": eth_r,
                "sol_r": sol_r,
                "bar_ms": int(bar[0]) if bar else 0,
            }
            bar_bj = ""
            if bar:
                bar_bj = datetime.fromtimestamp(int(bar[0]) / 1000.0, tz=BJ).strftime(
                    "%H:%M"
                )
            n_flat = self._apply_major_up_flat(day, up=up, btc_r=btc_r)
            log.info(
                "major flat prepared hour=%s bar=%s up=%s btc=%s shorts=%d flat=%d sec=%.2f",
                hour_open.strftime("%Y-%m-%dT%H"),
                bar_bj or "-",
                up,
                None if btc_r is None else round(float(btc_r), 6),
                n_short,
                n_flat,
                time.time() - t0,
            )
        finally:
            self._major_flat_preparing_hour = 0
            self._major_flat_prepare_done.set()

    def _take_major_flat_prepared(self, day_str: str) -> dict | None:
        try:
            _, hour_ts = _bj_hour_open_ms()
        except Exception:
            return None
        if int(self._major_flat_preparing_hour or 0) == int(hour_ts):
            self._major_flat_prepare_done.wait(3.0)
        row = self._major_flat_prepared
        if not isinstance(row, dict):
            return None
        if int(row.get("hour_ts") or 0) != int(hour_ts):
            return None
        if str(row.get("day") or "") != str(day_str) or row.get("skip"):
            return None
        return row

    def warm_major_flat_1m(self) -> None:
        """Fallback only. The decision is normally ready before the hour."""
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        try:
            _, hour_ts = _bj_hour_open_ms()
        except Exception:
            hour_ts = 0
        if int(self._major_flat_preparing_hour or 0) == int(hour_ts):
            return
        prev = self._major_flat_prepared
        if (
            isinstance(prev, dict)
            and int(prev.get("hour_ts") or 0) == int(hour_ts)
            and not prev.get("skip")
        ):
            return
        if not self._major_flat_would_fetch(day):
            return
        insts = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")

        def _one(inst: str) -> None:
            try:
                self._ensure_inst_bj_day_open(inst, day)
                self._closed_1m_bar(inst)
            except Exception as e:
                log.warning("major flat 1m warm %s: %s", inst, e)

        for inst in insts:
            threading.Thread(
                target=_one,
                args=(inst,),
                name=f"major-1m-{inst[:3]}",
                daemon=True,
            ).start()

    def _apply_major_up_flat(self, day_str: str, *, up: bool, btc_r: float | None) -> int:
        """Close shorts when majors are up. Returns how many closes succeeded."""
        if up and bool(getattr(self.cfg, "major_up_sticky_day", False)):
            self.state.major_block_day = day_str
        blocked = up or (
            bool(getattr(self.cfg, "major_up_sticky_day", False))
            and str(self.state.major_block_day or "") == day_str
        )
        if not blocked:
            return 0
        mfb = float(getattr(self.cfg, "major_flat_min_btc", 0) or 0)
        if mfb > 0:
            if btc_r is None:
                btc_r, _, _ = self._majors_day_rets(day_str)
            if btc_r is None or float(btc_r) <= mfb:
                return 0
        shorts = [
            leg
            for leg in list(self.state.open_legs)
            if self._leg_side(leg) == "short"
        ]
        if not shorts:
            return 0
        n = self._flatten_legs(shorts, "major_up_flat")
        cool_h = float(getattr(self.cfg, "major_flat_short_cool_h", 0) or 0)
        if cool_h > 0 and n > 0:
            until = time.time() + cool_h * 3600.0
            self.state.major_flat_short_cool_until = max(
                float(self.state.major_flat_short_cool_until or 0), until
            )
        log.warning("major_up flat shorts n=%s day=%s", n, day_str)
        try:
            self._save_state()
        except Exception as e:
            log.warning("save after major_up flat: %s", e)
        return n

    def _maybe_flat_shorts_major_up(
        self, day_str: str, *, use_prepared: bool = False
    ) -> None:
        """Flat shorts on majors-up.

        Called once at a non-entry hour. Entry hours flatten inside
        ``prepare_major_flat_before_hour`` about 50s earlier. Poll ticks
        do not call this.
        """
        if not self._major_flat_would_fetch(day_str):
            return
        cached = (
            self._take_major_flat_prepared(day_str) if use_prepared else None
        )
        if cached is not None:
            up = bool(cached.get("up"))
            btc_r = cached.get("btc_r")
        else:
            up = self._majors_up_day_open(day_str)
            btc_r = None
        self._apply_major_up_flat(day_str, up=up, btc_r=btc_r)

    def _bt_shorts_blocked_majors_only(self, day_str: str) -> bool:
        """BT ``shorts_blocked_by_major``: majors-up / sticky only (no SL cool).

        Cool clocks gate short *fills* separately; they must NOT arm flip-long
        early-return (else cool day skips the whole tick unlike BT).
        """
        if not (
            bool(getattr(self.cfg, "flat_short_on_major_up", False))
            or bool(getattr(self.cfg, "major_reclaim_day_open", False))
            or float(getattr(self.cfg, "skip_major_up", 0) or 0) > 0
        ):
            return False
        if (
            bool(getattr(self.cfg, "major_up_sticky_day", False))
            and str(self.state.major_block_day or "") == day_str
        ):
            return True
        return self._majors_up_day_open(day_str)

    def _shorts_blocked_by_major(self, day_str: str) -> bool:
        """Skip short board: BT majors gate + live cool clocks (entry-only)."""
        if self._shorts_board_cool_blocked(day_str):
            return True
        if self._major_flat_short_cool_blocked():
            return True
        return self._bt_shorts_blocked_majors_only(day_str)

    def _daily_sl_cap_blocked(self) -> bool:
        cap = int(getattr(self.cfg, "daily_sl_cap", 0) or 0)
        if cap <= 0:
            return False
        return int(self.state.day_sl_count or 0) >= cap

    def _inst_in_trail_cool(self, inst_id: str, *, now: float | None = None) -> bool:
        until = float((self.state.trail_cool_until or {}).get(str(inst_id) or "") or 0)
        if until <= 0:
            return False
        now_ts = float(now if now is not None else time.time())
        return until > now_ts

    def _mark_trail_cool(self, inst_id: str) -> None:
        sec = float(getattr(self.cfg, "trail_cool_h", 0) or 0) * 3600.0
        if sec <= 0:
            return
        inst = str(inst_id or "")
        if not inst:
            return
        until = time.time() + sec
        prev = float((self.state.trail_cool_until or {}).get(inst) or 0)
        self.state.trail_cool_until[inst] = max(prev, until)
        log.info("trail cool %s until=%.0f (%.0fs)", inst, until, sec)

    def _leg_peak_ret(self, leg: dict[str, Any], last: float) -> float:
        entry = float(leg.get("entry") or 0)
        if entry <= 0 or last <= 0:
            return float(leg.get("peak_ret") or 0)
        side = self._leg_side(leg)
        if side == "long":
            ret = last / entry - 1.0
        else:
            ret = (entry - last) / entry
        prev = float(leg.get("peak_ret") or 0)
        peak = max(prev, float(ret))
        leg["peak_ret"] = peak
        if peak > prev + 1e-15:
            leg["peak_ts"] = float(time.time())
        elif not float(leg.get("peak_ts") or 0):
            leg["peak_ts"] = float(leg.get("opened_ts") or time.time())
        return peak

    def _bj01_rev_on(self) -> bool:
        return bool(getattr(self.cfg, "bj01_rev_entry", False))

    def _mark_bj01_h0_long_div(
        self,
        leg: dict[str, Any],
        *,
        reason: str = "",
        hit_ts: float | None = None,
    ) -> None:
        """Long flat at or before that BJ day's 01:00 → skip the H1 wave.

        Ledger reasons: div_exit, bj_carry_1h_flat, sl, liq. The leg does not
        have to have opened at hour 0. Trail and shallow_mae do not mark.
        Carry uses the 00:00 bar end (00:59:59.999), not wall clock after 01:00.
        """
        if not self._bj01_rev_on():
            return
        if not bool(getattr(self.cfg, "bj01_skip_h1_after_h0_long_div", False)):
            return
        if self._leg_side(leg) != "long":
            return
        why = str(reason or "")
        if why not in ("div_exit", "bj_carry_1h_flat", "sl", "liq"):
            return
        try:
            if why == "bj_carry_1h_flat":
                hour_ms = int(self.state.bj_carry_hour_ms or 0)
                if hour_ms <= 0:
                    return
                hit = (float(hour_ms) + float(HOUR_MS) - 1.0) / 1000.0
            elif hit_ts is not None and float(hit_ts) > 0:
                hit = float(hit_ts)
            else:
                hit = time.time()
            hit_dt = datetime.fromtimestamp(hit, tz=BJ)
            hit_day = hit_dt.strftime("%Y-%m-%d")
            h1_open = (
                datetime.strptime(hit_day + " 01:00:00", "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=BJ)
                .timestamp()
            )
            if hit <= float(h1_open) + 1e-6:
                days = list(self.state.bj01_h0_long_div_days or [])
                if hit_day not in days:
                    days.append(hit_day)
                    self.state.bj01_h0_long_div_days = days[-14:]
                    log.info(
                        "bj01 long flat before 01:00 → skip H1 day=%s reason=%s",
                        hit_day,
                        why,
                    )
        except Exception as e:
            log.warning("bj01 h0div mark: %s", e)

    def _mark_bj01_next_hour_long_cool(
        self,
        leg: dict[str, Any],
        *,
        reason: str = "",
        hit_ts: float | None = None,
    ) -> None:
        """Long wash → block new longs next BJ hour (A hourly probe)."""
        if not self._bj01_rev_on():
            return
        if not bool(getattr(self.cfg, "bj01_next_hour_cool_after_long_wash", False)):
            return
        if self._leg_side(leg) != "long":
            return
        why = str(reason or "")
        if why not in (
            "div_exit",
            "bj_carry_1h_flat",
            "sl",
            "liq",
            "shallow_mae",
            "soft_peak_mae",
        ):
            return
        try:
            if why == "bj_carry_1h_flat":
                hour_ms = int(self.state.bj_carry_hour_ms or 0)
                if hour_ms <= 0:
                    return
                hit = (float(hour_ms) + float(HOUR_MS) - 1.0) / 1000.0
            elif hit_ts is not None and float(hit_ts) > 0:
                hit = float(hit_ts)
            else:
                hit = time.time()
            next_dt = datetime.fromtimestamp(hit + 3600.0, tz=BJ)
            key = f"{next_dt.strftime('%Y-%m-%d')}:{int(next_dt.strftime('%H'))}"
            cool = list(self.state.bj01_long_cool_hours or [])
            if key not in cool:
                cool.append(key)
                self.state.bj01_long_cool_hours = cool[-48:]
                log.info("bj01 next-hour long cool %s reason=%s", key, why)
        except Exception as e:
            log.warning("bj01 next-hour cool mark: %s", e)

    def _leg_mae_ret(self, leg: dict[str, Any], adv_px: float) -> float:
        """Ratchet adverse excursion from entry (BT mae_ret parity)."""
        entry = float(leg.get("entry") or 0)
        if entry <= 0 or adv_px <= 0:
            return float(leg.get("mae_ret") or 0)
        side = self._leg_side(leg)
        if side == "long":
            adv = (entry - adv_px) / entry
        else:
            adv = (adv_px - entry) / entry
        prev = float(leg.get("mae_ret") or 0)
        mae = max(prev, float(adv))
        leg["mae_ret"] = mae
        return mae

    def _process_peak_stall(self) -> int:
        """Peak stalled ≥N min under cap while red → flatten (打板基线)."""
        stall_min = float(getattr(self.cfg, "peak_stall_min", 0) or 0)
        if stall_min <= 0 or not self.state.open_legs:
            return 0
        cap = float(getattr(self.cfg, "peak_stall_cap", 0) or 0)
        if cap <= 0:
            cap = 0.01
        stall_sec = stall_min * 60.0
        minute = int(time.time()) // 60
        if int(getattr(self, "_peak_stall_done_minute", -1) or -1) == minute:
            return 0
        to_flat: list[dict[str, Any]] = []
        now_ts = time.time()
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0:
                continue
            # Ratchet peak from fav extreme first (same 1m as trail).
            entry_ms = self._leg_entry_ms(leg)
            fav = self._closed_1m_fav(
                inst, self._leg_side(leg), entry_ms=entry_ms
            )
            if fav > 0:
                self._leg_peak_ret(leg, fav)
            last = self._closed_1m_close(inst)
            if last <= 0:
                continue
            side = self._leg_side(leg)
            rc = (last / entry - 1.0) if side == "long" else (entry - last) / entry
            peak = float(leg.get("peak_ret") or 0)
            peak_ts = float(leg.get("peak_ts") or leg.get("opened_ts") or 0)
            if peak_ts <= 0:
                leg["peak_ts"] = float(leg.get("opened_ts") or now_ts)
                peak_ts = float(leg["peak_ts"])
            if rc >= -1e-8:
                continue
            if peak >= cap - 1e-15:
                continue
            if now_ts - peak_ts < stall_sec - 1e-9:
                continue
            to_flat.append(leg)
        self._peak_stall_done_minute = minute
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "peak_stall")
        if n:
            log.warning(
                "peak_stall closed=%s stall_min=%.0f cap=%.4f",
                n,
                stall_min,
                cap,
            )
        return n

    def _process_shallow_mae(self) -> int:
        """Peak <cap + MAE≥thr while red → flatten (D sm08L long-only)."""
        thr = float(getattr(self.cfg, "shallow_mae_thr", 0) or 0)
        if thr <= 0 or not self.state.open_legs:
            return 0
        cap = float(getattr(self.cfg, "shallow_mae_peak_cap", 0) or 0)
        if cap <= 0:
            cap = 0.01
        long_only = bool(getattr(self.cfg, "shallow_mae_long_only", False))
        minute = int(time.time()) // 60
        if int(getattr(self, "_shallow_mae_done_minute", -1) or -1) == minute:
            return 0
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0:
                continue
            side = self._leg_side(leg)
            if long_only and side != "long":
                continue
            entry_ms = self._leg_entry_ms(leg)
            fav = self._closed_1m_fav(inst, side, entry_ms=entry_ms)
            if fav > 0:
                self._leg_peak_ret(leg, fav)
            adv_px = self._closed_1m_adv(inst, side, entry_ms=entry_ms)
            if adv_px > 0:
                self._leg_mae_ret(leg, adv_px)
            last = self._closed_1m_close(inst)
            if last <= 0:
                continue
            rc = (last / entry - 1.0) if side == "long" else (entry - last) / entry
            peak = float(leg.get("peak_ret") or 0)
            mae = float(leg.get("mae_ret") or 0)
            if rc >= -1e-8:
                continue
            if peak >= cap - 1e-15:
                continue
            if mae < thr - 1e-15:
                continue
            to_flat.append(leg)
        self._shallow_mae_done_minute = minute
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "shallow_mae")
        if n:
            log.warning(
                "shallow_mae closed=%s thr=%.4f cap=%.4f long_only=%s",
                n,
                thr,
                cap,
                long_only,
            )
        return n

    def _process_soft_peak_mae(self) -> int:
        """Peak in [lo, hi) + MAE≥thr while red → flatten (ACT soft-peak shape)."""
        thr = float(getattr(self.cfg, "soft_peak_mae_thr", 0) or 0)
        if thr <= 0 or not self.state.open_legs:
            return 0
        lo = float(getattr(self.cfg, "soft_peak_mae_lo", 0) or 0)
        hi = float(getattr(self.cfg, "soft_peak_mae_hi", 0) or 0)
        if lo <= 0:
            lo = 0.01
        if hi <= lo:
            hi = lo + 0.01
        long_only = bool(getattr(self.cfg, "soft_peak_mae_long_only", True))
        minute = int(time.time()) // 60
        if int(getattr(self, "_soft_peak_mae_done_minute", -1) or -1) == minute:
            return 0
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0:
                continue
            side = self._leg_side(leg)
            if long_only and side != "long":
                continue
            entry_ms = self._leg_entry_ms(leg)
            fav = self._closed_1m_fav(inst, side, entry_ms=entry_ms)
            if fav > 0:
                self._leg_peak_ret(leg, fav)
            adv_px = self._closed_1m_adv(inst, side, entry_ms=entry_ms)
            if adv_px > 0:
                self._leg_mae_ret(leg, adv_px)
            last = self._closed_1m_close(inst)
            if last <= 0:
                continue
            rc = (last / entry - 1.0) if side == "long" else (entry - last) / entry
            peak = float(leg.get("peak_ret") or 0)
            mae = float(leg.get("mae_ret") or 0)
            if rc >= -1e-8:
                continue
            if peak < lo - 1e-15 or peak >= hi - 1e-15:
                continue
            if mae < thr - 1e-15:
                continue
            to_flat.append(leg)
        self._soft_peak_mae_done_minute = minute
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "soft_peak_mae")
        if n:
            log.warning(
                "soft_peak_mae closed=%s thr=%.4f lo=%.4f hi=%.4f long_only=%s",
                n,
                thr,
                lo,
                hi,
                long_only,
            )
        return n

    def _process_ct_shape(self) -> int:
        """Flat a long still inside the first hour when the 30m CT shape holds.

        Same AND stack as the h60 backtest: peak under 1% (and optional
        min_peak floor), optional min/max hold minutes, no reclaim, stuck
        red, MAE and close loss, 30m down-count and net, last-15 net, and
        window highs that never touch entry. Off unless ct_shape_min > 0.
        """
        n_min = float(getattr(self.cfg, "ct_shape_min", 0) or 0)
        if n_min <= 0 or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_ct_shape_done_minute", -1) or -1) == minute:
            return 0
        self._ct_shape_done_minute = minute
        n_bars = int(n_min)
        peak_cap = float(getattr(self.cfg, "ct_shape_peak_cap", 0) or 0) or 0.01
        stuck_rc = float(getattr(self.cfg, "ct_shape_stuck_rc", 0) or 0) or 0.01
        close_rc = float(getattr(self.cfg, "ct_shape_close_rc", 0) or 0) or 0.03
        min_mae = float(getattr(self.cfg, "ct_shape_min_mae", 0) or 0) or 0.03
        win_down = int(getattr(self.cfg, "ct_shape_win_down", 0) or 0) or max(1, n_bars // 2)
        win_net = float(getattr(self.cfg, "ct_shape_win_net", 0) or 0) or 0.01
        net_last_need = float(getattr(self.cfg, "ct_shape_net_last", 0) or 0)
        max_bounce = float(getattr(self.cfg, "ct_shape_max_bounce", 0) or 0)
        no_touch = bool(getattr(self.cfg, "ct_shape_no_touch", False))
        max_hold = float(getattr(self.cfg, "ct_shape_max_hold_min", 0) or 0)
        min_hold = float(getattr(self.cfg, "ct_shape_min_hold_min", 0) or 0)
        min_peak = float(getattr(self.cfg, "ct_shape_min_peak", 0) or 0)
        long_only = bool(getattr(self.cfg, "ct_shape_long_only", True))
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0:
                continue
            side = self._leg_side(leg)
            if long_only and side != "long":
                continue
            if side != "long":
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            hold_ms = now_ms - int(opened * 1000)
            if hold_ms < n_bars * 60_000:
                continue
            if min_hold > 0 and hold_ms < int(min_hold * 60_000):
                continue
            if max_hold > 0 and hold_ms >= int(max_hold * 60_000):
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=90, refresh_tip=True) or []
            except Exception as e:
                log.warning("ct_shape 1m %s: %s", inst, e)
                continue
            closes: list[float] = []
            highs: list[float] = []
            lows: list[float] = []
            peak = mae = 0.0
            noreclaim = stuck = 0
            entry_ms = int(opened * 1000)
            for r in rows:
                try:
                    t = int(float(r[0]))
                    h = float(r[2])
                    l = float(r[3])
                    c = float(r[4])
                except Exception:
                    continue
                if t + 59_999 < entry_ms or t + 60_000 > now_ms or c <= 0:
                    continue
                rc = c / entry - 1.0
                peak = max(peak, h / entry - 1.0)
                mae = max(mae, (entry - l) / entry)
                noreclaim = 0 if c >= entry - 1e-15 else noreclaim + 1
                if peak < peak_cap - 1e-15 and rc <= -stuck_rc + 1e-15:
                    stuck += 1
                else:
                    stuck = 0
                closes.append(c)
                highs.append(h)
                lows.append(l)
            if (
                len(closes) < n_bars
                or peak >= peak_cap - 1e-15
                or (min_peak > 0 and peak < min_peak - 1e-15)
                or noreclaim < n_bars
                or stuck < n_bars
                or mae < min_mae - 1e-15
            ):
                continue
            rc = closes[-1] / entry - 1.0
            if rc > -close_rc + 1e-15:
                continue
            win = closes[-n_bars:]
            c0 = float(win[0])
            if c0 <= 1e-15:
                continue
            downs = sum(1 for i in range(1, n_bars) if win[i] < win[i - 1] - 1e-15)
            net = (c0 - float(win[-1])) / c0
            half = max(1, n_bars // 2)
            w_last = win[-half:]
            net_last = (float(w_last[0]) - float(w_last[-1])) / float(w_last[0])
            if downs < win_down or net < win_net - 1e-15:
                continue
            if net_last_need > 0 and net_last < net_last_need - 1e-15:
                continue
            if no_touch and any(px >= entry - 1e-15 for px in highs[-n_bars:]):
                continue
            if max_bounce > 0:
                bounce = (max(win) - min(lows[-n_bars:])) / entry
                if bounce > max_bounce + 1e-15:
                    continue
            leg["peak_ret"] = peak
            leg["mae_ret"] = mae
            to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "ct_shape")
        if n:
            log.warning("ct_shape closed=%s min=%s max_hold=%s", n, n_bars, max_hold)
        return n

    def _process_vh_exit(self) -> int:
        """Flat a long at the close of the hour after its entry hour.

        Same AND stack as the backtest ``vh_exit`` flag. Times are floored to
        the entry minute so a fill a few seconds after the hour still sees the
        same closed 1m bars. Off unless cfg.vh_exit.
        """
        if not bool(getattr(self.cfg, "vh_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_vh_exit_done_minute", -1) or -1) == minute:
            return 0
        self._vh_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("vh_checked"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            entry_minute = (entry_ms // 60_000) * 60_000
            t0h = (entry_ms // HOUR_MS) * HOUR_MS
            decide = t0h + 2 * HOUR_MS - 60_000
            if now_ms < decide + 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=400, refresh_tip=True) or []
            except Exception as e:
                log.warning("vh_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue

            def _bar(ts: int) -> tuple[float, float, float, float] | None:
                got = by.get(int(ts))
                if not got or got[0] <= 0 or got[3] <= 0:
                    return None
                return got

            ok_pre = False
            for mins in (60, 90):
                t_pre = entry_minute - mins * 60_000
                op = None
                for dt in range(0, 3):
                    got = _bar(t_pre - dt * 60_000)
                    if got is not None:
                        op = got[0]
                        break
                if op is None or op <= 0 or (entry - op) / op < 0.05 - 1e-15:
                    continue
                hi = entry
                tt = t_pre
                while tt < entry_minute:
                    got = _bar(tt)
                    if got is not None:
                        hi = max(hi, got[1])
                    tt += 60_000
                if 0 <= (hi - entry) / entry <= 0.005 + 1e-15:
                    ok_pre = True
                    break
            h0 = _bar(t0h)
            h0_last = _bar(t0h + 59 * 60_000)
            c15 = _bar(entry_minute + 14 * 60_000)
            dec = _bar(decide)
            if h0 is None or h0_last is None or c15 is None or dec is None:
                continue
            peak90 = 0.0
            best = -9.0
            tt = entry_minute
            end90 = entry_minute + 90 * 60_000
            while tt < end90:
                got = _bar(tt)
                if got is not None:
                    fav = got[1] / entry - 1.0
                    peak90 = max(peak90, fav)
                    if tt >= entry_minute + 15 * 60_000:
                        best = max(best, fav)
                tt += 60_000
            body_neg = h0_last[3] / h0[0] - 1.0 < 0
            still_down = dec[3] < h0_last[3]
            c15_rc = c15[3] / entry - 1.0
            matched = (
                ok_pre
                and c15_rc < 0
                and peak90 < 0.03 - 1e-15
                and -8 < best <= 0.005 + 1e-15
                and body_neg
                and still_down
            )
            if matched:
                to_flat.append(leg)
            else:
                leg["vh_checked"] = True
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "vh_exit")
        if n:
            log.warning("vh_exit closed=%s", n)
        return n

    def _process_park4_exit(self) -> int:
        """Flat a long at the 1m that closes entry_minute+4h.

        First-30m high in [1%, 3%) and still that high, ETH 1m close over the
        window not down, last-hour down steps >= 30. Same stack as the
        backtest ``park4_exit`` flag. Off unless cfg.park4_exit.
        """
        if not bool(getattr(self.cfg, "park4_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_park4_exit_done_minute", -1) or -1) == minute:
            return 0
        self._park4_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        eth_by: dict[int, float] | None = None
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("park4_checked"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            t0m = (entry_ms // 60_000) * 60_000
            end = t0m + 4 * HOUR_MS
            decide = end - 60_000
            if now_ms < decide + 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=400, refresh_tip=True) or []
            except Exception as e:
                log.warning("park4_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float]] = {}
            for r in rows:
                try:
                    ts = int(float(r[0]))
                    h = float(r[2])
                    c = float(r[4])
                    if h > 0 and c > 0:
                        by[ts] = (h, float(r[3]), c)
                except Exception:
                    continue
            if decide not in by:
                continue
            peak = 0.0
            peak_ts = t0m
            closes: list[float] = []
            tt = t0m
            while tt < end:
                got = by.get(tt)
                if got is not None and tt + 59_999 >= entry_ms:
                    h, _l, c = got
                    fav = h / entry - 1.0
                    if fav > peak + 1e-15:
                        peak = fav
                        peak_ts = tt
                    closes.append(c)
                tt += 60_000
            shape = (
                0.01 - 1e-15 <= peak < 0.03 - 1e-15
                and 0 <= peak_ts - t0m <= 30 * 60_000
            )
            last = closes[-60:]
            red = sum(1 for i in range(1, len(last)) if last[i] < last[i - 1])
            if not shape or red < 30:
                leg["park4_checked"] = True
                continue
            if eth_by is None:
                eth_by = {}
                try:
                    erows = ensure_candles(
                        "ETH-USDT-SWAP", "1m", limit=400, refresh_tip=True
                    ) or []
                except Exception as e:
                    log.warning("park4_exit ETH 1m: %s", e)
                    erows = []
                for r in erows:
                    try:
                        c = float(r[4])
                        if c > 0:
                            eth_by[int(float(r[0]))] = c
                    except Exception:
                        continue

            def _eth(minute_open: int, book: dict[int, float] = eth_by) -> float:
                for back in range(0, 3):
                    c = book.get(int(minute_open) - back * 60_000)
                    if c and c > 0:
                        return float(c)
                return 0.0

            eth0 = _eth(t0m)
            eth1 = _eth(decide)
            if eth0 <= 0 or eth1 <= 0:
                continue
            if eth1 / eth0 - 1.0 >= 0:
                to_flat.append(leg)
            else:
                leg["park4_checked"] = True
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "park4_exit")
        if n:
            log.warning("park4_exit closed=%s", n)
        return n

    def _process_fade3_exit(self) -> int:
        """Flat a long at the last 1m of the hour after its entry hour.

        15m close below entry, peak through that bar in [1%, 3%), best high
        from minute 15 through that bar still <= -1%, entry-hour body red,
        and the next hour's close still below the entry-hour close. Same
        stack as the backtest ``fade3_exit`` flag. Off unless cfg.fade3_exit.
        """
        if not bool(getattr(self.cfg, "fade3_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_fade3_exit_done_minute", -1) or -1) == minute:
            return 0
        self._fade3_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("fade3_checked"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            entry_minute = (entry_ms // 60_000) * 60_000
            t0h = (entry_ms // HOUR_MS) * HOUR_MS
            decide = t0h + 2 * HOUR_MS - 60_000
            if now_ms < decide + 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=400, refresh_tip=True) or []
            except Exception as e:
                log.warning("fade3_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue

            def _bar(ts: int) -> tuple[float, float, float, float] | None:
                got = by.get(int(ts))
                if not got or got[0] <= 0 or got[3] <= 0:
                    return None
                return got

            h0 = _bar(t0h)
            h0_last = _bar(t0h + 59 * 60_000)
            c15 = _bar(entry_minute + 14 * 60_000)
            dec = _bar(decide)
            if h0 is None or h0_last is None or c15 is None or dec is None:
                continue
            peak = 0.0
            best = -9.0
            tt = entry_minute
            while tt <= decide:
                got = _bar(tt)
                if got is not None:
                    fav = got[1] / entry - 1.0
                    peak = max(peak, fav)
                    if tt >= entry_minute + 15 * 60_000:
                        best = max(best, fav)
                tt += 60_000
            body_neg = h0_last[3] / h0[0] - 1.0 < 0
            still_down = dec[3] < h0_last[3]
            c15_rc = c15[3] / entry - 1.0
            matched = (
                c15_rc < 0
                and 0.01 - 1e-15 <= peak < 0.03 - 1e-15
                and -8.0 < best <= -0.01 + 1e-15
                and body_neg
                and still_down
            )
            if matched:
                to_flat.append(leg)
            else:
                leg["fade3_checked"] = True
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "fade3_exit")
        if n:
            log.warning("fade3_exit closed=%s", n)
        return n

    def _process_act10_exit(self) -> int:
        """Flat a long on ACT grind→bounce→regrind (event-driven).

        Soft peak [1%,2%) in first 2h; after peak ≥4h with deep ≤−2% and
        ≥70 minutes close ≤−2%, recognize bounce (high in [-1%,+1%)); then
        regrind ≥1h with red-frac ≥0.52; fire when close ≤ prior-60m open
        (+0.2%) and rc ≤−2%; no peak reclaim; peak ≥2% cancels. Same as BT
        ``act10_exit``. Off unless cfg.act10_exit.
        """
        if not bool(getattr(self.cfg, "act10_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_act10_exit_done_minute", -1) or -1) == minute:
            return 0
        self._act10_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        grind_ms = 4 * HOUR_MS
        below2_min = 70
        regrind_ms = HOUR_MS
        regrind_red = 0.52
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("act10_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            t0m = (entry_ms // 60_000) * 60_000
            # Need at least grind+bounce+regrind room before any fire.
            if now_ms < t0m + grind_ms + regrind_ms:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=1500, refresh_tip=True) or []
            except Exception as e:
                log.warning("act10_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float]] = {}
            for r in rows:
                try:
                    ts = int(float(r[0]))
                    o = float(r[1])
                    h = float(r[2])
                    c = float(r[4])
                    if h > 0 and c > 0:
                        by[ts] = (o, h, c)
                except Exception:
                    continue
            t_pre = entry_ms - 60 * 60_000
            launch60 = 0.0
            for back in range(0, 3):
                got = by.get(int(t_pre) - back * 60_000)
                if got and got[0] > 0:
                    launch60 = float(got[0])
                    break
            if launch60 <= 0:
                continue
            peak = 0.0
            peak_ts = t0m
            reclaim = False
            deep = 0.0
            below2 = 0
            near_ts = 0
            re_red = 0
            re_n = 0
            re_prev: float | None = None
            fire = False
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            tt = t0m
            while tt <= last_closed:
                got = by.get(tt)
                if got is not None and tt + 59_999 >= entry_ms:
                    _o, h, c = got
                    fav = h / entry - 1.0
                    rc = c / entry - 1.0
                    if fav > peak + 1e-15:
                        peak = fav
                        peak_ts = tt
                        reclaim = False
                    elif peak_ts > t0m and tt > peak_ts and rc >= peak - 1e-15:
                        reclaim = True
                    if peak >= 0.02 - 1e-15:
                        leg["act10_dead"] = True
                        fire = False
                        break
                    if rc < deep:
                        deep = rc
                    if near_ts <= 0 and rc <= -0.02 + 1e-15:
                        below2 += 1
                    soft_ok = (
                        0.01 - 1e-15 <= peak < 0.02 - 1e-15
                        and 0 <= peak_ts - t0m <= 2 * HOUR_MS
                    )
                    if (
                        near_ts <= 0
                        and soft_ok
                        and peak_ts > 0
                        and tt >= peak_ts + grind_ms
                        and deep <= -0.02 + 1e-15
                        and below2 >= below2_min
                        and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
                    ):
                        near_ts = tt
                        re_red = 0
                        re_n = 0
                        re_prev = None
                    if near_ts > 0 and tt > near_ts:
                        re_n += 1
                        if re_prev is not None and c < re_prev:
                            re_red += 1
                        re_prev = c
                        re_frac = re_red / max(re_n - 1, 1) if re_n > 1 else 0.0
                        if (
                            soft_ok
                            and not reclaim
                            and tt - near_ts >= regrind_ms
                            and re_frac >= regrind_red - 1e-15
                            and c <= launch60 * 1.002 + 1e-12
                            and rc <= -0.02 + 1e-15
                        ):
                            fire = True
                            break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "act10_exit")
        if n:
            log.warning("act10_exit closed=%s", n)
        return n

    def _process_wif_exit(self) -> int:
        """Flat a never-green grinding long when the path matches (WIF shape).

        Seed two-phase: first-hour MAE≥3%; after first MAE≥3% grind≥600m;
        peak still <0.5%; MAE≥6%; still red; never reclaimed.
        Peak≥0.5% or reclaim cancels. Same as BT ``wif_exit``.
        Off unless cfg.wif_exit.
        """
        if not bool(getattr(self.cfg, "wif_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_wif_exit_done_minute", -1) or -1) == minute:
            return 0
        self._wif_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("wif_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            entry_minute = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: mae3 then +600m (seed two-phase).
            if last_closed < entry_minute + 599 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("wif_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            peak = 0.0
            mae = 0.0
            mae60 = 0.0
            mae3_ts: int | None = None
            reclaim = False
            fire = False
            end60 = entry_minute + 60 * 60_000
            tt = entry_minute
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is not None and got[0] > 0 and got[3] > 0:
                    h, l, c = got[1], got[2], got[3]
                    fav = h / entry - 1.0
                    adv = (entry - l) / entry
                    rc = c / entry - 1.0
                    peak = max(peak, fav)
                    mae = max(mae, adv)
                    if tt < end60:
                        mae60 = max(mae60, adv)
                    if mae3_ts is None and mae >= 0.03 - 1e-15:
                        mae3_ts = int(tt)
                    if c >= entry - 1e-15:
                        reclaim = True
                    if peak >= 0.005 - 1e-15 or reclaim:
                        leg["wif_dead"] = True
                        break
                    grind_ok = (
                        mae3_ts is not None
                        and (tt - mae3_ts) // 60_000 + 1 >= 600
                    )
                    if (
                        grind_ok
                        and peak < 0.005 - 1e-15
                        and mae >= 0.06 - 1e-15
                        and mae60 >= 0.03 - 1e-15
                        and rc < 0
                        and not reclaim
                    ):
                        fire = True
                        break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "wif_exit")
        if n:
            log.warning("wif_exit closed=%s", n)
        return n

    def _process_aave_exit(self) -> int:
        """Flat soft-peak then dump long (AAVE shape). Same as BT ``aave_exit``.

        Soft: first reach ≥1% within 2h at hold≥8m (path peak from 0, not trail).
        Fire: hold≥4h, path peak<3%, rc≤−5% still red, after first rc≤−1% never reclaim.
        Peak≥3% cancels. Off unless cfg.aave_exit.
        """
        if not bool(getattr(self.cfg, "aave_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_aave_exit_done_minute", -1) or -1) == minute:
            return 0
        self._aave_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("aave_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            aave_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: hold ≥ 240m.
            if last_closed < aave_t0m + 239 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("aave_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            soft_end = aave_t0m + 120 * 60_000
            path_peak = 0.0
            soft_hold_m: int | None = None
            soft_ok = False
            dump_ts: int | None = None
            reclaim = False
            fire = False
            tt = aave_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, _l, c = got[1], got[2], got[3]
                fav = h / entry - 1.0
                rc = c / entry - 1.0
                hold_m = (tt - aave_t0m) // 60_000 + 1
                if fav > path_peak:
                    path_peak = fav
                if path_peak >= 0.03 - 1e-15:
                    leg["aave_dead"] = True
                    break
                if (
                    soft_hold_m is None
                    and path_peak >= 0.01 - 1e-15
                    and tt <= soft_end
                ):
                    soft_hold_m = int(hold_m)
                    soft_ok = soft_hold_m >= 8
                if dump_ts is None and rc <= -0.01 + 1e-15:
                    dump_ts = int(tt)
                if dump_ts is not None and c >= entry - 1e-15:
                    reclaim = True
                if (
                    soft_ok
                    and dump_ts is not None
                    and not reclaim
                    and hold_m >= 240
                    and path_peak < 0.03 - 1e-15
                    and rc <= -0.05 + 1e-15
                    and rc < 0
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "aave_exit")
        if n:
            log.warning("aave_exit closed=%s", n)
        return n

    def _process_pnut_exit(self) -> int:
        """Flat early-soft then late MAE5 long (PNUT shape). Same as BT ``pnut_exit``.

        Soft: first reach ≥1% within 2h at hold≤15m. After mae≥3%, close once >−2%.
        Fire: first mae≥5% at hold≥600, still red, path peak<3%. Peak≥3% or soft>15m cancels.
        Does not cancel on reclaim-to-entry. Off unless cfg.pnut_exit.
        """
        if not bool(getattr(self.cfg, "pnut_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_pnut_exit_done_minute", -1) or -1) == minute:
            return 0
        self._pnut_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("pnut_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            pnut_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: first mae5 hold ≥ 600m.
            if last_closed < pnut_t0m + 599 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("pnut_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            soft_end = pnut_t0m + 120 * 60_000
            path_peak = 0.0
            mae = 0.0
            soft_hold_m: int | None = None
            soft_ok = False
            mae3_seen = False
            eased = False
            mae5_first_m: int | None = None
            fire = False
            tt = pnut_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, l, c = got[1], got[2], got[3]
                if h <= 0 or l <= 0 or c <= 0:
                    tt += 60_000
                    continue
                fav = h / entry - 1.0
                adv = (entry - l) / entry
                rc = c / entry - 1.0
                hold_m = (tt - pnut_t0m) // 60_000 + 1
                if fav > path_peak:
                    path_peak = fav
                if adv > mae:
                    mae = adv
                if path_peak >= 0.03 - 1e-15:
                    leg["pnut_dead"] = True
                    break
                if (
                    soft_hold_m is None
                    and path_peak >= 0.01 - 1e-15
                    and tt <= soft_end
                ):
                    soft_hold_m = int(hold_m)
                    if soft_hold_m <= 15:
                        soft_ok = True
                    else:
                        leg["pnut_dead"] = True
                        break
                if not mae3_seen and mae >= 0.03 - 1e-15:
                    mae3_seen = True
                if mae3_seen and rc > -0.02 + 1e-15:
                    eased = True
                if mae5_first_m is None and mae >= 0.05 - 1e-15:
                    mae5_first_m = int(hold_m)
                if (
                    soft_ok
                    and eased
                    and mae5_first_m is not None
                    and mae5_first_m >= 600
                    and hold_m >= mae5_first_m
                    and path_peak < 0.03 - 1e-15
                    and mae >= 0.05 - 1e-15
                    and rc < 0
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "pnut_exit")
        if n:
            log.warning("pnut_exit closed=%s", n)
        return n

    def _process_fart_exit(self) -> int:
        """Flat fake-peak then dump long (FART shape). Same as BT ``fart_exit``.

        Peak ever ≥0.5% and always <1%; first 60m mae≥2%; after mae2 close once >−1%;
        after mae3 never close >−1.5%; fire hold≥60 + mae≥5% + rc≤−5% still red.
        Peak≥1% or ease after mae3 cancels. Off unless cfg.fart_exit.
        """
        if not bool(getattr(self.cfg, "fart_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_fart_exit_done_minute", -1) or -1) == minute:
            return 0
        self._fart_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("fart_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            fart_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: hold ≥ 60m.
            if last_closed < fart_t0m + 59 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("fart_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            path_peak = 0.0
            mae = 0.0
            mae_h1 = 0.0
            ease_mae2 = False
            saw_mae3 = False
            fire = False
            tt = fart_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, l, c = got[1], got[2], got[3]
                if h <= 0 or l <= 0 or c <= 0:
                    tt += 60_000
                    continue
                fav = h / entry - 1.0
                adv = (entry - l) / entry
                rc = c / entry - 1.0
                hold_m = (tt - fart_t0m) // 60_000 + 1
                if fav > path_peak:
                    path_peak = fav
                if adv > mae:
                    mae = adv
                if hold_m <= 60 and adv > mae_h1:
                    mae_h1 = adv
                if path_peak >= 0.01 - 1e-15:
                    leg["fart_dead"] = True
                    break
                if mae >= 0.02 - 1e-15 and rc > -0.01 + 1e-15:
                    ease_mae2 = True
                if mae >= 0.03 - 1e-15:
                    saw_mae3 = True
                if saw_mae3 and rc > -0.015 + 1e-15:
                    leg["fart_dead"] = True
                    break
                if (
                    ease_mae2
                    and saw_mae3
                    and mae_h1 >= 0.02 - 1e-15
                    and path_peak >= 0.005 - 1e-15
                    and path_peak < 0.01 - 1e-15
                    and hold_m >= 60
                    and mae >= 0.05 - 1e-15
                    and rc <= -0.05 + 1e-15
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "fart_exit")
        if n:
            log.warning("fart_exit closed=%s", n)
        return n

    def _process_bera_exit(self) -> int:
        """Flat shallow-stuck short grind (BERA v5). Same as BT ``bera_exit``.

        Short: h60 mae≥3%; peak<0.4%; after mae3 hold≥30 soft rc>−2%; after soft
        mae≥4.5% cancels; deep rc≤−3% minutes≤25; soft in 90–120; hold≥120 and
        ≥30m after soft; fire mae∈[3%,4.5%) rc≤−2%. Off unless cfg.bera_exit.
        """
        if not bool(getattr(self.cfg, "bera_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_bera_exit_done_minute", -1) or -1) == minute:
            return 0
        self._bera_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "short":
                continue
            if leg.get("bera_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            bera_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            if last_closed < bera_t0m + 119 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("bera_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            peak = mae = h60 = 0.0
            seen_mae3 = False
            soft = False
            soft_ts: int | None = None
            soft_90120 = False
            deep_m = 0
            fire = False
            tt = bera_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, l, c = got[1], got[2], got[3]
                if h <= 0 or l <= 0 or c <= 0:
                    tt += 60_000
                    continue
                fav = (entry - l) / entry
                adv = (h - entry) / entry
                rc = (entry - c) / entry
                hold_m = (tt - bera_t0m) // 60_000 + 1
                if fav > peak:
                    peak = fav
                if adv > mae:
                    mae = adv
                if hold_m <= 60 and adv > h60:
                    h60 = adv
                if peak >= 0.004 - 1e-15:
                    leg["bera_dead"] = True
                    break
                if hold_m > 60 and h60 < 0.03 - 1e-15:
                    leg["bera_dead"] = True
                    break
                if mae >= 0.03 - 1e-15:
                    seen_mae3 = True
                if seen_mae3 and rc <= -0.03 + 1e-15:
                    deep_m += 1
                    if deep_m > 25:
                        leg["bera_dead"] = True
                        break
                if (
                    seen_mae3
                    and not soft
                    and hold_m >= 30
                    and rc > -0.02 + 1e-15
                ):
                    soft = True
                    soft_ts = int(tt)
                if seen_mae3 and 90 <= hold_m <= 120 and rc > -0.02 + 1e-15:
                    soft_90120 = True
                if soft and mae >= 0.045 - 1e-15:
                    leg["bera_dead"] = True
                    break
                if (
                    soft
                    and soft_ts is not None
                    and soft_90120
                    and h60 >= 0.03 - 1e-15
                    and peak < 0.004 - 1e-15
                    and deep_m <= 25
                    and hold_m >= 120
                    and (tt - soft_ts) // 60_000 >= 30
                    and mae >= 0.03 - 1e-15
                    and mae < 0.045 - 1e-15
                    and rc <= -0.02 + 1e-15
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "bera_exit")
        if n:
            log.warning("bera_exit closed=%s", n)
        return n

    def _process_cap_exit(self) -> int:
        """Flat soft-peak waterfall long (CAP v5). Same as BT ``cap_exit``.

        Peak ∈[2%,3%); after peak max 1m close-rc ≥+1%; hold ∈[35,65);
        mae≥5% and rc≤−5% still red → flat. Peak≥3% cancels. Off unless cfg.cap_exit.
        """
        if not bool(getattr(self.cfg, "cap_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_cap_exit_done_minute", -1) or -1) == minute:
            return 0
        self._cap_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "long":
                continue
            if leg.get("cap_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            cap_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: hold ≥ 35m.
            if last_closed < cap_t0m + 34 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("cap_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            path_peak = 0.0
            mae = 0.0
            max_rc_after: float | None = None
            fire = False
            tt = cap_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, l, c = got[1], got[2], got[3]
                if h <= 0 or l <= 0 or c <= 0:
                    tt += 60_000
                    continue
                fav = h / entry - 1.0
                adv = (entry - l) / entry
                rc = c / entry - 1.0
                hold_m = (tt - cap_t0m) // 60_000 + 1
                if fav > path_peak:
                    path_peak = fav
                    max_rc_after = rc
                elif path_peak >= 0.02 - 1e-15:
                    if max_rc_after is None or rc > max_rc_after + 1e-15:
                        max_rc_after = rc
                if adv > mae:
                    mae = adv
                if path_peak >= 0.03 - 1e-15:
                    leg["cap_dead"] = True
                    break
                if (
                    path_peak >= 0.02 - 1e-15
                    and path_peak < 0.03 - 1e-15
                    and max_rc_after is not None
                    and max_rc_after >= 0.01 - 1e-15
                    and 35 <= hold_m < 65
                    and mae >= 0.05 - 1e-15
                    and rc <= -0.05 + 1e-15
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "cap_exit")
        if n:
            log.warning("cap_exit closed=%s", n)
        return n

    def _process_dood_exit(self) -> int:
        """Flat soft-peak reverse short (DOOD v3). Same as BT ``dood_exit``.

        Peak ∈[1.8%,3) with peak minute ≤15; after peak mae≥3%; hold ∈[10,40);
        mae≥5% and rc≤−3% still red → flat. Peak≥3% cancels. Off unless cfg.dood_exit.
        """
        if not bool(getattr(self.cfg, "dood_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_dood_exit_done_minute", -1) or -1) == minute:
            return 0
        self._dood_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "short":
                continue
            if leg.get("dood_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            dood_t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest fire: hold ≥ 10m.
            if last_closed < dood_t0m + 9 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("dood_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            path_peak = 0.0
            peak_m: int | None = None
            mae = 0.0
            seen_mae3 = False
            fire = False
            tt = dood_t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                h, l, c = got[1], got[2], got[3]
                if h <= 0 or l <= 0 or c <= 0:
                    tt += 60_000
                    continue
                fav = (entry - l) / entry
                adv = (h - entry) / entry
                rc = (entry - c) / entry
                hold_m = (tt - dood_t0m) // 60_000 + 1
                if fav > path_peak + 1e-15:
                    path_peak = float(fav)
                    peak_m = int(hold_m)
                if adv > mae + 1e-15:
                    mae = float(adv)
                if path_peak >= 0.03 - 1e-15:
                    leg["dood_dead"] = True
                    break
                if mae >= 0.03 - 1e-15:
                    seen_mae3 = True
                if (
                    path_peak >= 0.018 - 1e-15
                    and path_peak < 0.03 - 1e-15
                    and peak_m is not None
                    and int(peak_m) <= 15
                    and seen_mae3
                    and 10 <= hold_m < 40
                    and mae >= 0.05 - 1e-15
                    and rc <= -0.03 + 1e-15
                ):
                    fire = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "dood_exit")
        if n:
            log.warning("dood_exit closed=%s", n)
        return n

    def _process_aixbt_exit(self) -> int:
        """Flat grinding short matching AIXBT first-touch 5% shape. Same as BT ``aixbt_exit``.

        Short only: peak_fav<0.6%; first close-adv≥1% in hold[5,15]; max close-adv
        in first 60m ≥3.5%; first close-adv≥5% in [80,150] (no earlier 5%); no reclaim
        before that; fire on that dump5 bar if close-adv≥4.9% and still red.
        Off unless cfg.aixbt_exit.
        """
        if not bool(getattr(self.cfg, "aixbt_exit", False)) or not self.state.open_legs:
            return 0
        minute = int(time.time()) // 60
        if int(getattr(self, "_aixbt_exit_done_minute", -1) or -1) == minute:
            return 0
        self._aixbt_exit_done_minute = minute
        now_ms = int(time.time() * 1000)
        to_flat: list[dict[str, Any]] = []
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            entry = float(leg.get("entry") or 0)
            if not inst or entry <= 0 or self._leg_side(leg) != "short":
                continue
            if leg.get("aixbt_dead"):
                continue
            opened = float(leg.get("opened_ts") or 0)
            if opened <= 0:
                continue
            entry_ms = int(opened * 1000.0)
            t0m = (entry_ms // 60_000) * 60_000
            last_closed = (now_ms // 60_000) * 60_000 - 60_000
            # Earliest possible fire: hold 80m.
            if last_closed < t0m + 79 * 60_000:
                continue
            try:
                rows = ensure_candles(inst, "1m", limit=2000, refresh_tip=True) or []
            except Exception as e:
                log.warning("aixbt_exit 1m %s: %s", inst, e)
                continue
            by: dict[int, tuple[float, float, float, float]] = {}
            for r in rows:
                try:
                    by[int(float(r[0]))] = (
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                except Exception:
                    continue
            path_peak = 0.0
            dump1: int | None = None
            dump5: int | None = None
            max60 = 0.0
            dead = False
            fire = False
            tt = t0m
            while tt <= last_closed:
                got = by.get(int(tt))
                if got is None or got[0] <= 0 or got[3] <= 0:
                    tt += 60_000
                    continue
                if tt + 59_999 < entry_ms:
                    tt += 60_000
                    continue
                _o, _h, l, c = got
                fav = (entry - l) / entry
                close_adv = (c - entry) / entry
                hold_m = (tt - t0m) // 60_000 + 1
                if fav > path_peak:
                    path_peak = fav
                if path_peak >= 0.006 - 1e-15:
                    dead = True
                    leg["aixbt_dead"] = True
                    break
                if dump1 is not None and dump5 is None and c <= entry + 1e-15:
                    dead = True
                    leg["aixbt_dead"] = True
                    break
                if dump1 is None and close_adv >= 0.01 - 1e-15:
                    if hold_m < 5 or hold_m > 15:
                        dead = True
                        leg["aixbt_dead"] = True
                        break
                    dump1 = int(hold_m)
                if dump5 is None and close_adv >= 0.05 - 1e-15:
                    dump5 = int(hold_m)
                    if dump5 < 80 or dump5 > 150:
                        dead = True
                        leg["aixbt_dead"] = True
                        break
                if hold_m <= 60:
                    max60 = max(max60, close_adv)
                if (
                    not dead
                    and dump1 is not None
                    and dump5 is not None
                    and 80 <= dump5 <= 150
                    and max60 >= 0.035 - 1e-15
                    and path_peak < 0.006 - 1e-15
                    and hold_m == dump5
                    and close_adv >= 0.049 - 1e-15
                    and close_adv > 0
                ):
                    fire = True
                    break
                if hold_m > 150 and dump5 is None:
                    dead = True
                    leg["aixbt_dead"] = True
                    break
                tt += 60_000
            if fire:
                to_flat.append(leg)
        if not to_flat:
            return 0
        n = self._flatten_legs(to_flat, "aixbt_exit")
        if n:
            log.warning("aixbt_exit closed=%s", n)
        return n

    def _bj01_synth_hour_open_row(self, inst: str, hour_ts: int) -> list[str] | None:
        """Current-hour 1H is often not on disk yet at :00. Use freeze/ticker open (same as rank)."""
        if int(getattr(self, "_thin_open_hour", 0) or 0) == int(hour_ts):
            try:
                forced = float((self._thin_open_px or {}).get(str(inst)) or 0)
            except Exception:
                forced = 0.0
            if forced > 0:
                ts = str(int(hour_ts))
                s = str(forced)
                return [ts, s, s, s, s, "0", "0", "0"]
        o = 0.0
        fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
        try:
            o = float((fr.get("px") or {}).get(str(inst)) or 0)
        except Exception:
            o = 0.0
        if o <= 0:
            try:
                o = float((self._px_last or {}).get(str(inst)) or 0)
            except Exception:
                o = 0.0
        if o <= 0:
            return None
        ts = str(int(hour_ts))
        s = str(o)
        return [ts, s, s, s, s, "0", "0", "0"]

    def _bj01_1h_map(self, inst: str, hour_ts: int) -> dict[int, list]:
        """Load 1H bars for pool/turn. Hot path: disk only — no per-coin HTTP tip.

        At hour open the forming 1H is not persisted yet (bg persist ~1–2min).
        Inject freeze/ticker open for that bar so bj01 wave is not blocked.
        """
        hts = int(hour_ts)
        rows = self._load_1h_rows_tip(inst, need_ts=hts, allow_tip=False)
        by = {int(float(r[0])): r for r in (rows or []) if r}
        if hts not in by:
            syn = self._bj01_synth_hour_open_row(str(inst), hts)
            if syn is not None:
                by[hts] = syn
        return by

    def _bj01_ohlc_from_map(
        self, by: dict[int, list], hour_ts: int
    ) -> tuple[float, float, float] | None:
        row = by.get(int(hour_ts))
        if not row:
            return None
        try:
            o = float(row[1])
            h = float(row[2])
            l = float(row[3])
        except Exception:
            return None
        if o <= 0:
            return None
        return o, h, l

    def _bj01_hour_open_ret(
        self, inst: str, hour_ts: int, lookback_h: int = 1, *, by: dict[int, list] | None = None
    ) -> float | None:
        """open(t) / open(t−Nh) − 1 (BT ``_bj01_hour_open_ret``)."""
        m = by if by is not None else self._bj01_1h_map(inst, int(hour_ts))
        cur = self._bj01_ohlc_from_map(m, int(hour_ts))
        if not cur:
            return None
        ref_ts = int(hour_ts) - max(1, int(lookback_h)) * HOUR_MS
        ref = self._bj01_ohlc_from_map(m, ref_ts)
        if not ref:
            return None
        o, _h, _l = cur
        o_ref = ref[0]
        if o <= 0 or o_ref <= 0:
            return None
        return o / o_ref - 1.0

    def _bj01_prior_swing(
        self,
        inst: str,
        hour_ts: int,
        *,
        want_pump: bool,
        min_abs: float,
        by: dict[int, list] | None = None,
    ) -> bool:
        """Nh 窗内曾更极端一侧（BT ``_bj01_prior_swing``）。"""
        m = by if by is not None else self._bj01_1h_map(inst, int(hour_ts))
        cur = self._bj01_ohlc_from_map(m, int(hour_ts))
        if not cur:
            return False
        o_now = cur[0]
        if o_now <= 0:
            return False
        rh = max(2, int(getattr(self.cfg, "board_rank_h", 6) or 6))
        xs: list[float] = []
        for k in range(1, rh + 1):
            ref = self._bj01_ohlc_from_map(m, int(hour_ts) - k * HOUR_MS)
            if not ref:
                continue
            if ref[0] > 0:
                xs.append(ref[0])
        if not xs:
            return False
        thr = max(0.0, float(min_abs))
        if want_pump:
            return max(xs) / o_now - 1.0 >= thr - 1e-15
        return o_now / min(xs) - 1.0 >= thr - 1e-15

    def _bj01_pool(
        self,
        board: dict[str, Any],
        *,
        long_board: bool,
        entry_side: str,
        skip_cool: bool = False,
    ) -> list[tuple[float, str, str, float, float, float, float, float]]:
        """BT-parity scored pool: (score, side, inst, rr, o, h, l, vol)."""
        side = "long" if str(entry_side).lower() == "long" else "short"
        rets = dict((board or {}).get("rets") or {})
        vols = dict((board or {}).get("vols") or {})
        if len(rets) < 8:
            return []
        vals = list(rets.values())
        disp = (max(vals) - min(vals)) if vals else 0.0
        min_disp = min(float(getattr(self.cfg, "min_disp", 0.08) or 0.08), 0.04)
        if disp < min_disp:
            return []
        hour_ts = 0
        try:
            hour_ts = int((int(board.get("hour_ts") or 0) // HOUR_MS) * HOUR_MS)
        except Exception:
            hour_ts = 0
        if hour_ts <= 0:
            try:
                from datetime import datetime as _dt

                now = _dt.now(BJ)
                hour_ts = int(
                    now.replace(minute=0, second=0, microsecond=0).timestamp() * 1000
                )
            except Exception:
                hour_ts = int(time.time() * 1000) // HOUR_MS * HOUR_MS
        ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        min_vol = float(getattr(self.cfg, "min_vol", 2e6) or 2e6)
        max_abs = self._eff_max_abs()
        min_abs = max(
            0.0,
            float(
                getattr(self.cfg, "bj01_min_abs_ret", 0)
                or getattr(self.cfg, "min_abs_ret", 0.02)
                or 0.02
            ),
        )
        turn_thr = max(0.0, float(getattr(self.cfg, "bj01_turn_thr", 0.0) or 0.0))
        scan_n = max(1, int(getattr(self.cfg, "bj01_scan_n", 80) or 80))
        deny = self._deny_set()
        now_ms = int(time.time() * 1000)
        min_age_on = float(getattr(self.cfg, "min_list_age_days", 0) or 0) > 0
        scored: list[tuple[float, str, str, float, float, float, float, float]] = []
        for inst, rr in ordered:
            inst_s = str(inst)
            if inst_s in deny:
                continue
            if min_age_on and self._inst_too_young(inst_s, now_ms):
                continue
            if not skip_cool and self._inst_entry_blocked(inst_s):
                continue
            try:
                rr_f = float(rr)
            except Exception:
                continue
            ar = abs(rr_f)
            if ar >= max_abs:
                continue
            if float(vols.get(inst_s) or 0) < min_vol:
                continue
            if long_board and rr_f <= 0:
                continue
            if (not long_board) and rr_f >= 0:
                continue
            if ar < min_abs:
                continue
            bars = self._bj01_1h_map(inst_s, int(hour_ts))
            t24_thr = max(
                0.0, float(getattr(self.cfg, "bj01_ticker_24h_min_abs", 0.0) or 0.0)
            )
            if t24_thr > 0:
                # ticker 24H ≈ open(H)/open(H-24h)（与 BT / last/open24h 同口径）
                t24 = self._bj01_hour_open_ret(
                    inst_s, int(hour_ts), 24, by=bars
                )
                if t24 is None or abs(float(t24)) + 1e-15 < t24_thr:
                    continue
            turn = self._bj01_hour_open_ret(inst_s, int(hour_ts), 1, by=bars)
            if turn is None:
                continue
            if side == "short":
                if turn >= -turn_thr - 1e-15:
                    continue
                if not self._bj01_prior_swing(
                    inst_s,
                    int(hour_ts),
                    want_pump=True,
                    min_abs=min_abs,
                    by=bars,
                ):
                    continue
            else:
                if turn <= turn_thr + 1e-15:
                    continue
                if not self._bj01_prior_swing(
                    inst_s,
                    int(hour_ts),
                    want_pump=False,
                    min_abs=min_abs,
                    by=bars,
                ):
                    continue
            skip_dd6 = max(0.0, float(getattr(self.cfg, "skip_dd_6h", 0.0) or 0.0))
            _dd6_l = getattr(self.cfg, "skip_dd_6h_long", None)
            if _dd6_l is None:
                dd6_thr = skip_dd6
            else:
                dd6_thr = (
                    max(0.0, float(_dd6_l or 0.0)) if side == "long" else skip_dd6
                )
            if dd6_thr > 0:
                adv = self._adverse_move_6h(str(inst_s), int(hour_ts), side=side)
                if adv is not None and float(adv) >= dd6_thr - 1e-15:
                    continue
            if self._skip_prior1h_ext(inst_s, int(hour_ts), side):
                continue
            ohlc = self._bj01_ohlc_from_map(bars, int(hour_ts))
            if not ohlc:
                continue
            o, h, l = ohlc
            score = ar * (1.0 + abs(float(turn)))
            scored.append(
                (
                    score,
                    side,
                    inst_s,
                    rr_f,
                    o,
                    h,
                    l,
                    float(vols.get(inst_s) or 0),
                )
            )
            if len(scored) >= scan_n:
                break
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored

    def _bj01_entry_board(self, board: dict[str, Any] | None) -> dict[str, Any] | None:
        """1H board used for bj01 picks. None when this hour's freeze is not ready."""
        hk, hour_ts_now = _bj_hour_open_ms()
        fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
        if (
            self._rank_freeze_key == hk
            and str(fr.get("kind") or "") == "1h"
            and isinstance(fr.get("rets"), dict)
            and len(fr.get("rets") or {}) >= 8
        ):
            try:
                hts = int((board or {}).get("hour_ts") or 0)
            except Exception:
                hts = 0
            if hts <= 0:
                hts = int(hour_ts_now)
            return {
                "rets": dict(fr.get("rets") or {}),
                "vols": dict(fr.get("vols") or {}),
                "px": dict(fr.get("px") or (board or {}).get("px") or {}),
                "hour_ts": hts,
            }
        if not _board_is_final_1h(board):
            return None
        return dict(board or {})

    def _shared_entry_jobs(
        self, jobs: list[tuple[str, int, list]]
    ) -> list[tuple[str, int, list]]:
        """Final shared names: rank cap and the second head-skip, before any account's holdings."""
        head_n = int(getattr(self.cfg, "skip_board_head", 0) or 0)
        max_rank = int(getattr(self.cfg, "max_board_pick_rank", 0) or 0)
        out: list[tuple[str, int, list]] = []
        for side, _cap, picks in jobs or []:
            rows = list(picks or [])
            if max_rank > 0:
                rows = rows[:max_rank]
            if head_n > 0:
                rows = rows[head_n:]
            if rows:
                out.append((str(side), len(rows), rows))
        return out

    def _bj01_build_pick_jobs(
        self,
        board: dict[str, Any],
        *,
        from_precompute: bool = False,
        account_blind: bool = False,
    ) -> tuple[list[tuple[str, int, list]], str | None]:
        """Build bj01 pick_jobs (BT ``_run_bj01_rev`` pool/dominate/pad parity).

        ``account_blind`` ignores this account's holdings and cooldowns so one
        plan can be copied to every account. Each account then drops names it
        already holds or cannot size.
        """
        from okxuai.f_major_up.dominate import freeze_board_side

        # Prefer the boundary thin plan (account-blind) so shared entry and
        # every account see the same names — do not re-thin at :00 with a
        # different skip set (19:00 live NEAR vs BT PONS).
        # Prefer ``div_entry_pre`` jobs; wait while overlay is still running.
        if not from_precompute and self._thin_pre_on():
            t_wait0 = time.time()
            deadline = t_wait0 + 5.0
            try:
                _, hour_ts_w = _bj_hour_open_ms()
            except Exception:
                hour_ts_w = 0
            while time.time() < deadline:
                if hour_ts_w and self._thin_div_entry_ready(int(hour_ts_w), board):
                    hit = self._thin_pre_hit(board)
                    if hit is not None:
                        return hit
                div_run = bool(getattr(self, "_thin_div_running", False))
                thin_run = bool(self._thin_pre_running)
                if not div_run and not thin_run and (time.time() - t_wait0) > 0.3:
                    break
                time.sleep(0.02)
            hit = self._thin_pre_hit(board)
            if hit is not None:
                return hit
        elif not from_precompute:
            hit = self._thin_pre_hit(board)
            if hit is not None:
                return hit

        wave_n = max(1, int(getattr(self.cfg, "bj01_wave_n", 3) or 3))
        new_per = max(0, int(getattr(self.cfg, "bj01_new_per_wave", 0) or 0))
        max_slots = max(1, int(self.cfg.max_slots or 6))
        n_held = 0 if account_blind else len(self.state.open_legs or [])
        room = max_slots if account_blind else max(0, max_slots - n_held)
        if new_per > 0:
            n_cap = min(new_per, room)
        else:
            n_cap = max(0, min(wave_n - n_held, room))
        if n_cap <= 0:
            return [], "bj01_slots_full"
        sk = max(0, int(getattr(self.cfg, "skip_board_head", 0) or 0))
        sk_l = sk
        sk_s = 0 if bool(getattr(self.cfg, "bj01_skip_head_long_only", False)) else sk
        pad_other = bool(getattr(self.cfg, "bj01_pad_other", True))
        long_max = max(0.0, float(getattr(self.cfg, "bj01_long_max_abs_ret", 0) or 0))
        want_n = n_cap * 3 if long_max > 0 else n_cap
        # Always select with D-side gates (same coins as D). Invert only flips
        # the final job side below — D short X → A long X.
        pool_l = self._bj01_pool(
            board, long_board=True, entry_side="long", skip_cool=account_blind
        )
        pool_s = self._bj01_pool(
            board, long_board=False, entry_side="short", skip_cool=account_blind
        )
        top_l = list(pool_l[sk_l : sk_l + n_cap])
        top_s = list(pool_s[sk_s : sk_s + n_cap])
        amp_l = sum(abs(float(x[3])) for x in top_l)
        amp_s = sum(abs(float(x[3])) for x in top_s)
        amp_ratio = float(
            getattr(self.cfg, "bj01_dom_amp_ratio", 0)
            or getattr(self.cfg, "dom_amp_ratio", 1.0)
            or 1.0
        )
        side = freeze_board_side(
            len(top_l), amp_l, len(top_s), amp_s, amp_ratio=amp_ratio
        )
        # A hourly sticky dominate (BT bj01_day_side_sticky parity).
        if bool(getattr(self.cfg, "bj01_day_side_sticky", False)):
            try:
                bj_day = datetime.now(tz=BJ).strftime("%Y-%m-%d")
            except Exception:
                bj_day = ""
            if str(self.state.bj01_day_side_day or "") != bj_day:
                self.state.bj01_day_side = ""
                self.state.bj01_day_side_day = bj_day
            sticky = str(self.state.bj01_day_side or "").lower()
            try:
                thr = float(self.cfg.day_flow_btc_thr or 0.01)
                btc_r, eth_r, sol_r = self._majors_day_rets(bj_day)
                if sticky == "short" and majors_thr_long(
                    btc_r, eth_r, thr, sol_ret=sol_r
                ):
                    sticky = ""
                    self.state.bj01_day_side = ""
                elif sticky == "long" and majors_thr_short(
                    btc_r, eth_r, thr, sol_ret=sol_r
                ):
                    sticky = ""
                    self.state.bj01_day_side = ""
            except Exception:
                pass
            if sticky in ("long", "short"):
                side = sticky
            elif side in ("long", "short"):
                self.state.bj01_day_side = str(side)
                self.state.bj01_day_side_day = bj_day
        if bool(getattr(self.cfg, "bj01_next_hour_cool_after_long_wash", False)):
            try:
                now_bj = datetime.now(tz=BJ)
                cool_key = f"{now_bj.strftime('%Y-%m-%d')}:{int(now_bj.strftime('%H'))}"
            except Exception:
                cool_key = ""
            if (
                side == "long"
                and cool_key
                and cool_key in set(self.state.bj01_long_cool_hours or [])
            ):
                return [], "bj01_next_hour_long_cool"
        held: set[str] = set()
        if not account_blind:
            held = {
                str(x.get("inst_id") or "")
                for x in (self.state.open_legs or [])
                if isinstance(x, dict)
            }
        px_map = dict((board or {}).get("px") or {})

        def _to_live(row: tuple) -> tuple[str, float, float]:
            inst = str(row[2])
            rr = float(row[3])
            o = float(row[4])
            last_px = float(px_map.get(inst) or 0)
            if last_px <= 0:
                last_px = o
            return (inst, last_px, rr)

        def _pad_from_other(primary: list, other: list, *, want: int) -> list:
            out: list = []
            seen: set[str] = set()
            for row in primary:
                inst = str(row[2])
                if not inst or inst in seen or inst in held:
                    continue
                seen.add(inst)
                out.append(row)
                if len(out) >= want:
                    return out
            rest = sorted(other, key=lambda x: float(x[0]), reverse=True)
            for row in rest:
                inst = str(row[2])
                if not inst or inst in seen or inst in held:
                    continue
                seen.add(inst)
                out.append(row)
                if len(out) >= want:
                    break
            return out

        scored_picks: list = []
        if side == "long" and (top_l or (pad_other and pool_s)):
            scored_picks = _pad_from_other(
                top_l, pool_s[sk_s:] if pad_other else [], want=want_n
            )
        elif side == "short" and (top_s or (pad_other and pool_l)):
            scored_picks = _pad_from_other(
                top_s, pool_l[sk_l:] if pad_other else [], want=want_n
            )
        else:
            # BT parity: mix (no dominate) — default merge both; no_long/skip probes.
            mix_pol = str(getattr(self.cfg, "bj01_mix_policy", "") or "").strip().lower()
            if mix_pol == "skip":
                return [], "bj01_mix_skip"
            merged = list(pool_l) + list(pool_s)
            if mix_pol == "no_long":
                merged = [r for r in merged if str(r[1]).lower() != "long"]
            merged.sort(key=lambda x: float(x[0]), reverse=True)
            if bool(getattr(self.cfg, "bj01_skip_head_long_only", False)) and sk_l > 0:
                dropped = 0
                trimmed: list = []
                for row in merged:
                    if dropped < sk_l and str(row[1]).lower() == "long":
                        dropped += 1
                        continue
                    trimmed.append(row)
                scored_picks = _pad_from_other(trimmed, [], want=want_n)
            else:
                scored_picks = _pad_from_other(merged[sk:], [], want=want_n)
            side = "mix"

        if not scored_picks:
            return [], "bj01_empty"

        # D baseline: skip_mild_thin after dominate (full-pool vol cut; BT parity).
        thin_mode = str(getattr(self.cfg, "bj01_thin_mode", "") or "").strip().lower()
        if thin_mode == "skip_mild_thin":
            from okxuai.f_bj01_thin import apply_skip_mild_thin, audit_thin_vol_cut

            univ = list(pool_l) + list(pool_s)
            thin_bugs = audit_thin_vol_cut(
                scored_picks,
                univ,
                vol_pct=float(getattr(self.cfg, "bj01_thin_vol_pct", 0.5) or 0.5),
                n_cap=n_cap,
            )
            for bug in thin_bugs:
                log.error("BUG bj01_thin %s", bug)
            unrel = any("thin_cut_unreliable" in str(b) for b in thin_bugs)
            if bool(getattr(self.cfg, "bj01_thin_skip_when_unreliable", False)) and unrel:
                log.info(
                    "bj01 skip_mild_thin bypass (thin_cut_unreliable) n_univ=%s n_cap=%s",
                    len(univ),
                    n_cap,
                )
            else:
                scored_picks, n_sk = apply_skip_mild_thin(
                    scored_picks,
                    pool_l=pool_l,
                    pool_s=pool_s,
                    n_cap=n_cap,
                    open_insts=held,
                    dominate_side=side if side in ("long", "short") else "mix",
                    pad_other=pad_other,
                    vol_pct=float(getattr(self.cfg, "bj01_thin_vol_pct", 0.5) or 0.5),
                    mild_ar=float(getattr(self.cfg, "bj01_mild_ar", 0.10) or 0.10),
                )
                if n_sk:
                    log.info(
                        "bj01 skip_mild_thin n_skip=%d kept=%d", n_sk, len(scored_picks)
                    )
            if not scored_picks:
                return [], "bj01_empty"

        if long_max > 0:
            scored_picks = [
                r
                for r in scored_picks
                if str(r[1]).lower() != "long"
                or abs(float(r[3])) + 1e-15 < long_max
            ]
            if not scored_picks:
                return [], "bj01_empty"

        # Blag runs once the boundary ticker is in, on this job list
        # (_thin_build_from_boundary / shared plan). The 4m close is already cached.

        by_side: dict[str, list] = {"long": [], "short": []}
        for row in scored_picks:
            s = str(row[1]).lower()
            if s not in by_side:
                continue
            by_side[s].append(_to_live(row))
        # Shared thin/precompute jobs stay D-sided. Per-account invert flips at
        # consume via ``_apply_bj01_invert_jobs`` (so D + A_XX can share one plan).
        jobs: list[tuple[str, int, list]] = []
        for s in ("long", "short"):
            if by_side[s]:
                n_side_now = 0
                if not account_blind:
                    n_side_now = sum(
                        1
                        for x in (self.state.open_legs or [])
                        if isinstance(x, dict) and self._leg_side(x) == s
                    )
                # BT: side_cap = already-held this side + this wave's names (not n_cap - held).
                side_cap = int(n_side_now + len(by_side[s]))
                jobs.append((s, side_cap, by_side[s]))
        # Do not invert here — shared thin plan must stay D-sided; each account
        # flips once when consuming jobs via ``_apply_bj01_invert_jobs``.
        picks = [r for _s, _c, sp in jobs for r in sp]
        if not picks:
            return [], "bj01_empty"
        n_long = sum(1 for s, _c, sp in jobs if s == "long" for _ in sp)
        n_short = sum(1 for s, _c, sp in jobs if s == "short" for _ in sp)
        if n_long >= n_short and n_long > 0:
            self.state.hedge_flow_side = "long"
        elif n_short > 0:
            self.state.hedge_flow_side = "short"
        log.info(
            "bj01 wave side=%s n_cap=%d long=%d/%.4f short=%d/%.4f picks=%d "
            "pool_l=%d pool_s=%d invert=%d",
            side or "mix",
            n_cap,
            len(top_l),
            amp_l,
            len(top_s),
            amp_s,
            len(picks),
            len(pool_l),
            len(pool_s),
            1 if bool(getattr(self.cfg, "bj01_invert_entry", False)) else 0,
        )
        return jobs, None

    def _leg_trail_peak_tick(self, leg: dict[str, Any], last: float) -> float:
        """Ratchet peak from the closed 1m favorable extreme (long=high, short=low)."""
        if last > 0:
            return self._leg_peak_ret(leg, last)
        return float(leg.get("peak_ret") or 0)

    def _trail_floor_sl_px(self, leg: dict[str, Any], peak: float) -> float | None:
        arm, gap = self._eff_trail_arm_gap()
        min_dist = max(0.0, float(getattr(self.cfg, "trail_min_dist", 0.0) or 0.0))
        eff_gap = max(gap, min_dist)
        if arm <= 0 or peak < arm - 1e-15:
            return None
        floor = max(0.0, peak - eff_gap)
        entry = float(leg.get("entry") or 0)
        inst = str(leg.get("inst_id") or "")
        if entry <= 0 or not inst:
            return None
        side = self._leg_side(leg)
        if side == "long":
            return self._round_px(inst, entry * (1.0 + floor))
        return self._round_px(inst, entry * (1.0 - floor))

    def _trail_exch_last(
        self, inst: str, px: dict[str, float] | None = None
    ) -> float:
        """Ticker last for a trail market-close. Peak comes from the closed 1m bar."""
        inst_s = str(inst or "")
        if not inst_s:
            return 0.0
        for src in (
            (px or {}).get(inst_s),
            self._px_last.get(inst_s),
        ):
            try:
                v = float(src or 0)
            except Exception:
                v = 0.0
            if v > 0:
                return v
        v = float(self._last_px_inst(inst_s) or 0)
        if v > 0:
            self._px_last[inst_s] = v
        return v

    def _close_leg_trail_through_floor(
        self,
        leg: dict[str, Any],
        last: float,
        floor_px: float,
    ) -> bool:
        """Last already crossed trail floor → market close (do not amend SL)."""
        inst = str(leg.get("inst_id") or "")
        side = self._leg_side(leg)
        if not inst:
            return False
        leg["trail_armed"] = True
        try:
            leg["sl"] = float(floor_px)
        except Exception:
            pass
        log.info(
            "trail through floor → market close %s %s last=%s floor=%s peak=%.4f",
            side,
            inst,
            last,
            floor_px,
            float(leg.get("peak_ret") or 0),
        )
        ok = self._close_inst(
            inst,
            sz=float(leg.get("sz") or 0) or None,
            side=side,
        )
        if not ok:
            log.warning("trail through floor close fail %s %s", side, inst)
            return False
        self.state.open_legs = [x for x in self.state.open_legs if x is not leg]
        self._finalize_leg_closed(inst, leg, hit_sl=True)
        if self._inst_local_legs(inst, side):
            try:
                self._reattach_sl_remaining(inst, side)
            except Exception as e:
                log.warning("trail through floor reattach %s: %s", inst, e)
        return True

    def _trail_1s_cursor_init(self, leg: dict[str, Any], now_ms: int) -> None:
        """Do not replay seconds from before this process saw the leg.

        A fill from the last few seconds still includes its entry second, matching
        BT ``t >= entry_ts``. An older leg starts at the last closed second.
        """
        if leg.get("trail_1s_ts"):
            return
        opened_ms = int(float(leg.get("opened_ts") or 0) * 1000)
        if opened_ms > 0 and now_ms - opened_ms < 3000:
            leg["trail_1s_ts"] = opened_ms - 1000
        else:
            leg["trail_1s_ts"] = (int(now_ms) // 1000) * 1000 - 1000

    def _persist_trail_1s_now(self, inst: str, rows: list) -> None:
        try:
            from bt_intrabar import save_1s_hour_shard
        except Exception as e:
            log.warning("trail 1s persist import: %s", e)
            return
        by_hour: dict[int, list] = {}
        for r in rows:
            try:
                ts = int(float(r[0]))
            except Exception:
                continue
            hour = ts - (ts % HOUR_MS)
            by_hour.setdefault(hour, []).append(r)
        for hour, chunk in by_hour.items():
            try:
                save_1s_hour_shard(inst, hour, chunk)
            except Exception as e:
                log.warning("trail 1s persist %s: %s", inst, e)

    def _queue_trail_1s_persist(self, inst: str, rows: list) -> None:
        snap = [list(r[:5]) for r in rows if r]
        if not snap:
            return
        buf = getattr(self, "_trail_1s_pending", None)
        if not isinstance(buf, dict):
            buf = {}
            self._trail_1s_pending = buf
        buf.setdefault(inst, []).extend(snap)
        if self._entry_disk_quiet():
            return
        self._flush_trail_1s_pending()

    def _flush_trail_1s_pending(self) -> None:
        buf = getattr(self, "_trail_1s_pending", None)
        if not isinstance(buf, dict) or not buf:
            return
        self._trail_1s_pending = {}
        snap = {k: list(v) for k, v in buf.items()}

        def _job() -> None:
            for inst, rows in snap.items():
                self._persist_trail_1s_now(inst, rows)

        threading.Thread(target=_job, name="trail-1s-save", daemon=True).start()

    def _fetch_closed_1s(
        self, inst: str, since_ms: int, *, timeout: float = 0.8
    ) -> list[tuple[int, float, float, float, float]]:
        """Closed 1s bars with start ts >= since_ms. Forming second is skipped."""
        now_ms = int(time.time() * 1000)
        span = max(0, now_ms - int(since_ms))
        limit = min(120, max(5, int(span // 1000) + 3))
        sess = getattr(self, "_trail_1s_http", None)
        if sess is None:
            sess = requests.Session()
            sess.trust_env = False
            self._trail_1s_http = sess
        try:
            resp = sess.get(
                f"{PUBLIC}/api/v5/market/candles",
                params={"instId": inst, "bar": "1s", "limit": str(limit)},
                timeout=max(0.2, float(timeout)),
            )
            resp.raise_for_status()
            payload = resp.json()
            if str(payload.get("code")) != "0":
                raise RuntimeError(payload)
            raw = list(reversed(payload.get("data") or []))
        except Exception as e:
            log.warning("trail 1s %s: %s", inst, e)
            return []
        closed_rows: list = []
        out: list[tuple[int, float, float, float, float]] = []
        for r in raw:
            try:
                rt = int(float(r[0]))
                o = float(r[1])
                h = float(r[2])
                l = float(r[3])
                c = float(r[4])
            except Exception:
                continue
            if rt + 1000 > now_ms or c <= 0 or rt < int(since_ms):
                continue
            closed_rows.append(r)
            out.append((rt, o, h, l, c))
        out.sort(key=lambda x: x[0])
        if closed_rows:
            self._queue_trail_1s_persist(inst, closed_rows)
        return out

    def _trail_sync_closed_1s(
        self, *, px: dict[str, float] | None = None, fetch_timeout: float = 0.8
    ) -> bool:
        """Apply new closed 1s bars in order. Touch uses the prior peak, then ratchet."""
        changed = False
        if not self.state.open_legs:
            return False
        now_ms = int(time.time() * 1000)
        for leg in list(self.state.open_legs):
            self._trail_1s_cursor_init(leg, now_ms)
        earliest: dict[str, int] = {}
        for leg in self.state.open_legs:
            inst = str(leg.get("inst_id") or "")
            if not inst:
                continue
            since = int(leg.get("trail_1s_ts") or 0) + 1000
            prev = earliest.get(inst)
            earliest[inst] = since if prev is None else min(prev, since)
        bars_map = {
            inst: self._fetch_closed_1s(inst, since, timeout=fetch_timeout)
            for inst, since in earliest.items()
        }
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            if not inst:
                continue
            entry_ms = int(float(leg.get("opened_ts") or 0) * 1000)
            cursor = int(leg.get("trail_1s_ts") or 0)
            touched: float | None = None
            for rt, o, h, l, _c in bars_map.get(inst) or []:
                if rt <= cursor:
                    continue
                if entry_ms > 0 and rt < entry_ms:
                    leg["trail_1s_ts"] = rt
                    cursor = rt
                    continue
                floor_px = self._trail_floor_sl_px(
                    leg, float(leg.get("peak_ret") or 0)
                )
                if _trail_bar_touched(side, o, h, l, floor_px):
                    touched = float(floor_px or 0)
                    leg["trail_1s_ts"] = rt
                    break
                fav = h if side == "long" else l
                prev_peak = float(leg.get("peak_ret") or 0)
                if fav > 0:
                    peak = self._leg_peak_ret(leg, fav)
                    if peak > prev_peak + 1e-15:
                        changed = True
                leg["trail_1s_ts"] = rt
                cursor = rt
            if touched is None or touched <= 0:
                continue
            last = self._trail_exch_last(inst, px)
            if self._close_leg_trail_through_floor(
                leg, last or touched, touched
            ):
                changed = True
        return changed

    def _trail_sync_closed_1m(
        self, *, px: dict[str, float] | None = None
    ) -> bool:
        """One closed 1m bar. The resting exchange stop is the exit.

        A touch of the stop already on the exchange is that order's fill.
        Do not cancel it and send another market close. At the bar's close,
        one check: peak takes the favorable extreme of bars that end after
        the fill — including the entry minute once it closes (even if the
        fill was after that minute's open). Bars that fully ended at/before
        the fill must not raise peak (DOOD 2026-10-21 phantom trail). If the
        close is already through the new floor, that floor cannot be hung, so
        market-close. Otherwise the caller amends the exchange SL.
        """
        changed = False
        if not self.state.open_legs:
            return False
        for leg in list(self.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = self._leg_side(leg)
            if not inst:
                continue
            self._prime_trail_1m_cursor(leg)
            bar = self._closed_1m_bar(inst)
            if not bar:
                continue
            rt, o, h, l, c = bar
            prev = int(leg.get("trail_1m_ts") or 0)
            if rt <= prev:
                continue
            entry_ms = self._leg_entry_ms(leg)
            # No fill time → do not invent a peak from a prior closed minute.
            if entry_ms <= 0:
                continue
            if self._1m_bar_ends_at_or_before_entry(int(rt), entry_ms):
                leg["trail_1m_ts"] = max(prev, int(rt))
                continue
            floor_px = self._trail_floor_sl_px(leg, float(leg.get("peak_ret") or 0))
            leg["trail_1m_ts"] = rt
            if floor_px is not None and floor_px > 0:
                if side == "long":
                    touched = o <= float(floor_px) + 1e-12 or l <= float(floor_px) + 1e-12
                else:
                    touched = o >= float(floor_px) - 1e-12 or h >= float(floor_px) - 1e-12
                if touched:
                    continue
            fav = h if side == "long" else l
            prev_peak = float(leg.get("peak_ret") or 0)
            if fav > 0:
                peak = self._leg_peak_ret(leg, fav)
                if peak > prev_peak + 1e-15:
                    changed = True
            new_px = self._trail_floor_sl_px(leg, float(leg.get("peak_ret") or 0))
            if new_px is None or new_px <= 0 or c <= 0:
                continue
            through = (
                c <= float(new_px) + 1e-12
                if side == "long"
                else c >= float(new_px) - 1e-12
            )
            if not through:
                continue
            last = self._trail_exch_last(inst, px)
            if self._close_leg_trail_through_floor(leg, last or float(c), float(new_px)):
                changed = True
        return changed

    def _trail_protect_tick(
        self,
        *,
        px: dict[str, float] | None = None,
        fetch_timeout: float = 0.8,
    ) -> bool:
        """Closed-1m trail. The exchange stop exits when its price is touched.

        Peak is that minute's high (long) or low (short). If this close is
        already through the new floor, market-close because that order cannot
        be hung. Otherwise amend the exchange SL to the new floor.
        """
        changed = False
        if not self._trail_on() or not self.state.open_legs:
            return False
        lock = getattr(self, "_trail_1s_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._trail_1s_lock = lock
        if not lock.acquire(blocking=False):
            return False
        try:
            changed = self._trail_sync_closed_1m(px=px)
            if not self.state.open_legs:
                return changed
            if self.cfg.dry_run:
                for leg in list(self.state.open_legs):
                    inst = str(leg.get("inst_id") or "")
                    if not inst:
                        continue
                    peak = float(leg.get("peak_ret") or 0)
                    floor_px = self._trail_floor_sl_px(leg, peak)
                    if floor_px is None:
                        continue
                    if not leg.get("trail_armed"):
                        changed = True
                    leg["trail_armed"] = True
                    prev_sl = float(leg.get("sl") or 0)
                    leg["sl"] = float(floor_px)
                    if abs(prev_sl - float(floor_px)) > 1e-12:
                        changed = True
                return changed
            seen: set[tuple[str, str]] = set()
            for leg in list(self.state.open_legs):
                inst = str(leg.get("inst_id") or "")
                side = self._leg_side(leg)
                key = (inst, side)
                if not inst or key in seen:
                    continue
                seen.add(key)
                peak = float(leg.get("peak_ret") or 0)
                floor_px = self._trail_floor_sl_px(leg, peak)
                if floor_px is None:
                    continue
                cur_sl = float(leg.get("sl") or 0)
                if side == "long":
                    better = floor_px > cur_sl + 1e-12 or cur_sl <= 0
                else:
                    better = (cur_sl <= 0) or (floor_px < cur_sl - 1e-12)
                if not better:
                    # Already tightened to trail floor (or equal) → armed for exit accounting
                    if not leg.get("trail_armed"):
                        changed = True
                    leg["trail_armed"] = True
                    continue
                algos = self._pending_protect_algos(inst, side)
                sl_algos = [
                    a
                    for a in algos
                    if a.get("slTriggerPx") not in (None, "", "0")
                ]
                if not sl_algos:
                    # No exchange SL to amend — still lock local floor for soft/path
                    leg["sl"] = float(floor_px)
                    if not leg.get("trail_armed"):
                        changed = True
                    leg["trail_armed"] = True
                    changed = True
                    continue
                armed_ok = False
                for a in sl_algos:
                    aid = str(a.get("algoId") or "")
                    if not aid:
                        continue
                    try:
                        cur_trig = float(a.get("slTriggerPx") or 0)
                    except Exception:
                        cur_trig = 0.0
                    if side == "long":
                        tighten = floor_px > cur_trig + 1e-12 or cur_trig <= 0
                    else:
                        tighten = cur_trig <= 0 or floor_px < cur_trig - 1e-12
                    if not tighten:
                        # Already at/through floor on exchange → armed
                        if cur_trig > 0:
                            armed_ok = True
                            leg["sl"] = float(cur_trig)
                        continue
                    body = {
                        "instId": inst,
                        "algoId": aid,
                        "newSlTriggerPx": self._fmt_px(inst, floor_px),
                        "newSlOrdPx": self._protect_ord_px(inst, float(floor_px)),
                        "newSlTriggerPxType": "last",
                    }
                    try:
                        resp = self.client.amend_algo_order(body)
                        row = (resp.get("data") or [{}])[0]
                        sc = str(row.get("sCode") or "0")
                        if sc == "0":
                            leg["sl"] = float(floor_px)
                            armed_ok = True
                            changed = True
                            log.info(
                                "trail amend SL %s %s peak=%.4f floor_px=%s sCode=%s",
                                side,
                                inst,
                                peak,
                                floor_px,
                                sc,
                            )
                        else:
                            log.warning(
                                "trail amend fail %s %s sCode=%s %s",
                                side,
                                inst,
                                sc,
                                row.get("sMsg"),
                            )
                            if str(sc) in {"51278", "51280"}:
                                last2 = self._trail_exch_last(inst, px)
                                if last2 > 0 and self._last_through_sl(
                                    last2, float(floor_px), side
                                ):
                                    if self._close_leg_trail_through_floor(
                                        leg, last2, float(floor_px)
                                    ):
                                        armed_ok = True
                                        changed = True
                                    break
                    except Exception as e:
                        log.warning("trail amend %s: %s", inst, e)
                        err = str(e)
                        if "51278" in err or "51280" in err:
                            last2 = self._trail_exch_last(inst, px)
                            if last2 > 0 and self._last_through_sl(
                                last2, float(floor_px), side
                            ):
                                if self._close_leg_trail_through_floor(
                                    leg, last2, float(floor_px)
                                ):
                                    armed_ok = True
                                    changed = True
                                break
                if armed_ok:
                    if not leg.get("trail_armed"):
                        changed = True
                    leg["trail_armed"] = True
            return changed
        finally:
            lock.release()

    def _trail_fast_loop_until(
        self,
        deadline: float,
        *,
        stop_flag: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Between full ticks: one trail sample per closed 1m bar."""
        fast = float(getattr(self.cfg, "trail_fast_sec", 0) or 0)
        if fast <= 0 or not self._trail_on():
            rem = deadline - time.time()
            if rem > 0:
                time.sleep(rem)
            return
        while True:
            if stop_flag and stop_flag():
                return
            now = time.time()
            if now >= deadline:
                return
            # Wake just after the minute so the 1m candle has closed.
            minute = math.floor(now / 60.0) * 60.0
            nxt = minute + 60.0
            wait = (nxt + 1.0) - now
            if fast > 1.0:
                wait = max(wait, fast)
            wait = min(max(0.0, wait), max(0.0, deadline - now))
            if wait > 0:
                time.sleep(wait)
            if stop_flag and stop_flag():
                return
            if time.time() >= deadline - 1e-6:
                return
            if not self.state.open_legs:
                continue
            try:
                if self._trail_protect_tick(px=self._px_last):
                    try:
                        self._save_state()
                    except Exception as e:
                        log.warning("trail fast save_state: %s", e)
            except Exception as e:
                log.warning("trail fast tick: %s", e)

    def _leg_is_stale_ghost(self, leg: dict[str, Any]) -> bool:
        """Local leg far past max-hold with no exchange size — prior-run ghost."""
        try:
            opened = float(leg.get("opened_ts") or 0)
        except Exception:
            opened = 0.0
        if opened <= 0:
            return True
        age = time.time() - opened
        # Ghost GC only — not trading max-hold. Time-flat OFF still uses a
        # reference hold so legs without exchange size get cleaned eventually.
        cfg_hold = float(self.cfg.max_hold_sec)
        ref_hold = cfg_hold if cfg_hold > 0 else LIVE_MAX_HOLD_DEFAULT_SEC
        return age > max(ref_hold * 2.0, GHOST_AGE_FLOOR_SEC)

    def _day_melt_blocked(self, eq: float, now: datetime) -> tuple[bool, Optional[str]]:
        """Block new entries when totalEq drawdown from BJ intraday peak >= frac."""
        del now
        self._last_total_eq = float(eq)
        frac = float(self.cfg.daily_loss_frac or 0)
        if frac <= 0 or not bool(self.cfg.daily_loss_enabled):
            return False, None
        eq_f = float(eq)
        peak = float(self.state.day_peak_eq or 0)
        if peak <= 0:
            if eq_f > 0:
                self.state.day_peak_eq = eq_f
                if float(self.state.day_start_eq or 0) <= 0:
                    self.state.day_start_eq = eq_f
                peak = eq_f
            else:
                return False, None
        elif eq_f > peak:
            self.state.day_peak_eq = eq_f
            peak = eq_f
        melt_line = peak * (1.0 - frac)
        if not self.state.day_melted and eq_f <= melt_line:
            self.state.day_melted = True
            log.warning(
                "DAY MELT trigger eq=%.2f peak=%.2f line=%.2f frac=%.0f%% cross_day=%s",
                eq_f,
                peak,
                melt_line,
                frac * 100.0,
                bool(self.cfg.daily_loss_cross_day),
            )
        elif (
            self.state.day_melted
            and not bool(self.cfg.daily_loss_cross_day)
            and eq_f > melt_line
        ):
            self.state.day_melted = False
            self.state.day_melt_unfreeze_n = int(self.state.day_melt_unfreeze_n or 0) + 1
            log.info(
                "DAY MELT unfreeze eq=%.2f peak=%.2f line=%.2f n=%d",
                eq_f,
                peak,
                melt_line,
                self.state.day_melt_unfreeze_n,
            )
        if self.state.day_melted:
            reason = (
                f"day_melt eq={eq_f:.2f} peak={peak:.2f} "
                f"frac={frac:.0%} cross_day={bool(self.cfg.daily_loss_cross_day)}"
            )
            return True, reason
        return False, None

    def _pos_upl_by_side(self) -> dict[tuple[str, str], float]:
        """Exchange unrealized PnL keyed by (instId, long|short)."""
        out: dict[tuple[str, str], float] = {}
        try:
            pos = self.client.get_positions(inst_type="SWAP")
        except Exception as e:
            log.warning("fullbook upl positions: %s", e)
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
            try:
                upl = float(p.get("upl") or 0)
            except Exception:
                upl = 0.0
            ps = str(p.get("posSide") or "").lower()
            if ps == "long":
                side = "long"
            elif ps == "short":
                side = "short"
            elif raw > 0:
                side = "long"
            else:
                side = "short"
            key = (inst, side)
            out[key] = float(out.get(key, 0.0)) + upl
        return out

    def _leg_mark_losing(
        self,
        leg: dict[str, Any],
        *,
        upl_map: dict[tuple[str, str], float] | None = None,
        px_map: dict[str, float] | None = None,
    ) -> bool:
        """True if this open leg is currently underwater."""
        inst = str(leg.get("inst_id") or "")
        side = self._leg_side(leg)
        if upl_map is not None and (inst, side) in upl_map:
            return float(upl_map[(inst, side)]) < 0.0
        entry = float(leg.get("entry") or 0)
        if entry <= 0 or not inst:
            return False
        last = 0.0
        if px_map:
            try:
                last = float(px_map.get(inst) or 0)
            except Exception:
                last = 0.0
        if last <= 0:
            return False
        if side == "long":
            return last < entry
        return last > entry

    def _fullbook_loss_condition(
        self, *, px_map: dict[str, float] | None = None
    ) -> tuple[bool, str]:
        """褰撳墠鏄惁婊¤冻锛氭弧浠撲笖浜忔崯鑵?鈮?frac*max_slots锛堜笉鍚凡鐔旀柇鐘舵€侊級銆?"""
        if not bool(self.cfg.fullbook_loss_enabled):
            return False, ""
        max_slots = max(1, int(self.cfg.max_slots))
        legs = list(self.state.open_legs or [])
        n = len(legs)
        if n < max_slots:
            return False, ""
        frac = float(self.cfg.fullbook_loss_frac or 0.75)
        need = max(1, int(math.ceil(frac * max_slots - 1e-12)))
        upl_map = None if self.cfg.dry_run else self._pos_upl_by_side()
        losing = sum(
            1
            for leg in legs
            if self._leg_mark_losing(leg, upl_map=upl_map, px_map=px_map)
        )
        if losing >= need:
            return True, f"fullbook_loss {losing}/{n}>={need} (frac={frac:.0%})"
        return False, ""

    def _maybe_fullbook_loss_circuit(
        self, *, px_map: dict[str, float] | None = None
    ) -> Optional[str]:
        if not bool(self.cfg.fullbook_loss_enabled):
            return None
        if bool(self.state.fullbook_loss_blocked):
            if bool(self.cfg.fullbook_loss_flat) and self.state.open_legs:
                n_flat = self._flatten_session_legs("fullbook_loss_flat")
                if n_flat:
                    log.warning(
                        "FULLBOOK LOSS re-flatten closed=%s remain=%s",
                        n_flat,
                        len(self.state.open_legs),
                    )
                    self._save_state()
            return "fullbook_loss_blocked"

        cond, detail = self._fullbook_loss_condition(px_map=px_map)
        now_ts = time.time()
        hold = float(self.cfg.fullbook_loss_hold_sec or 0.0)
        if not cond:
            if float(self.state.fullbook_loss_since or 0) > 0:
                log.info("FULLBOOK LOSS condition cleared (was pending)")
                self.state.fullbook_loss_since = 0.0
                self._save_state()
            return None

        since = float(self.state.fullbook_loss_since or 0)
        if since <= 0:
            self.state.fullbook_loss_since = now_ts
            self._save_state()
            log.warning(
                "FULLBOOK LOSS pending %s hold=%.0fs",
                detail,
                hold,
            )
            since = now_ts

        elapsed = now_ts - since
        if hold > 0 and elapsed < hold:
            left = hold - elapsed
            log.info(
                "FULLBOOK LOSS waiting %.0fs left (%s)",
                left,
                detail,
            )
            return None

        reason = f"{detail} held>={hold:.0f}s"
        self.state.fullbook_loss_blocked = True
        self.state.fullbook_loss_since = 0.0
        log.warning("FULLBOOK LOSS circuit ARM %s", reason)
        if bool(self.cfg.fullbook_loss_flat) and self.state.open_legs:
            n_flat = self._flatten_session_legs("fullbook_loss_flat")
            log.warning(
                "FULLBOOK LOSS flatten closed=%s remain=%s",
                n_flat,
                len(self.state.open_legs),
            )
        self._save_state()
        return reason

    def tick(
        self,
        *,
        board: dict[str, Any] | None = None,
        shared_entry: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        shared_entry: multi-account plan from the first account
        (``{"jobs": [...], "skip": ...}``). None = this account builds its own.
        """
        self._shared_entry_picks = False
        self._shared_fire = None
        self._shared_fire_hit = False
        if isinstance(shared_entry, dict):
            self._shared_fire = shared_entry.get("_fire")
        self._consec_sl_tick_keys: set[str] = set()
        now = datetime.now(BJ)
        tick_started = now
        # Wave already sent: join the barrier immediately. Otherwise trail/sync
        # before _commit leaves peers waiting 2s → BrokenBarrierError (19:00).
        if self._shared_fire is not None and not self._bj01_wave_pending(now):
            self.release_shared_fire()
        order_first = self._bj01_wave_pending(now)
        if order_first:
            self._disk_hold_for_order = True
            self._pool_mem_only = int(self._pool_mem_only) + 1
            self._pool_mem_tick = True
            self._defer_after_order(lambda: self.ensure_next_hour_board_stage())
        else:
            try:
                self.ensure_next_hour_board_stage()
            except Exception:
                pass
        hk_now, _ = _bj_hour_open_ms(now)
        prep: tuple[float, float] | None = None
        if self._bj01_wave_pending(now) and self._entry_freeze_ready(hk_now):
            prep = self.take_entry_prep(hk_now)
        if prep is not None:
            eq, avail = prep
            self._last_equity = eq
            log.info(
                "BOARD entry prep hit hour=%s eq=%.4f avail=%.4f",
                hk_now,
                eq,
                avail,
            )
        else:
            eq = self._equity()
        loss_streak_reason = self._ensure_bj_day(eq, now)
        prep_legs = len(self.state.open_legs) if prep is not None else -1
        if order_first:
            self._defer_after_order(lambda n=now: self._maybe_eval_bj_carry_1h(n))
        else:
            try:
                self._maybe_eval_bj_carry_1h(now)
            except Exception as e:
                log.warning("BJ carry_1h eval: %s", e)
        if prep is not None:
            mode_ok = bool(self._pos_mode_ok) or self._refresh_account_mode()
        else:
            avail = 0.0 if self.cfg.dry_run else self._avail_usdt()
            mode_ok = self._refresh_account_mode()
        # Never sync/flatten while position mode is unknown 鈥?wrong mode can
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
        # Risk first 鈥?never wait on trend candle network before sync/flatten.
        # Entry-hour prep already synced and scanned foreign orders before the freeze.
        if prep is None:
            self._sync_open_from_exchange()
        self._process_close_resolve_pending()
        # Cancel non-strategy pending first so manual limits cannot block flatten
        if prep is None:
            self._cancel_foreign_pending_orders()
            self._flatten_foreign_positions()
        # These do not change the names, side, or size of the order about to be sent.
        if order_first and not (self.state.funding_hedges or {}):
            self._defer_after_order(self._funding_hedge_tick)
        else:
            self._funding_hedge_tick()
        if order_first:
            self._defer_after_order(self._ensure_open_legs_have_sl)
            if self._chase_protect_on():
                self._defer_after_order(self._chase_protect_triggers_tick)
        else:
            self._ensure_open_legs_have_sl()
            if self._chase_protect_on():
                self._chase_protect_triggers_tick()
        if self._trail_on():
            px_now = self._px_last
            to = 0.35 if order_first else 0.8

            def _trail_later(px: Any = px_now, timeout: float = to) -> None:
                try:
                    self._trail_protect_tick(px=px, fetch_timeout=timeout)
                except Exception as e:
                    log.warning("trail tick: %s", e)

            if order_first:
                self._defer_after_order(_trail_later)
            else:
                _trail_later()
        day_str = now.strftime("%Y-%m-%d")
        if order_first:
            self._defer_after_order(self._process_peak_stall)
            self._defer_after_order(self._process_vh_exit)
            self._defer_after_order(self._process_park4_exit)
            self._defer_after_order(self._process_fade3_exit)
            self._defer_after_order(self._process_act10_exit)
            self._defer_after_order(self._process_wif_exit)
            self._defer_after_order(self._process_aave_exit)
            self._defer_after_order(self._process_pnut_exit)
            self._defer_after_order(self._process_fart_exit)
            self._defer_after_order(self._process_bera_exit)
            self._defer_after_order(self._process_cap_exit)
            self._defer_after_order(self._process_dood_exit)
            self._defer_after_order(self._process_aixbt_exit)
            self._defer_after_order(self._process_shallow_mae)
            self._defer_after_order(self._process_soft_peak_mae)
            self._defer_after_order(self._process_ct_shape)
            self._defer_after_order(self._process_div_exit)
        else:
            try:
                self._process_peak_stall()
            except Exception as e:
                log.warning("peak_stall: %s", e)
            try:
                self._process_vh_exit()
            except Exception as e:
                log.warning("vh_exit: %s", e)
            try:
                self._process_park4_exit()
            except Exception as e:
                log.warning("park4_exit: %s", e)
            try:
                self._process_fade3_exit()
            except Exception as e:
                log.warning("fade3_exit: %s", e)
            try:
                self._process_act10_exit()
            except Exception as e:
                log.warning("act10_exit: %s", e)
            try:
                self._process_wif_exit()
            except Exception as e:
                log.warning("wif_exit: %s", e)
            try:
                self._process_aave_exit()
            except Exception as e:
                log.warning("aave_exit: %s", e)
            try:
                self._process_pnut_exit()
            except Exception as e:
                log.warning("pnut_exit: %s", e)
            try:
                self._process_fart_exit()
            except Exception as e:
                log.warning("fart_exit: %s", e)
            try:
                self._process_bera_exit()
            except Exception as e:
                log.warning("bera_exit: %s", e)
            try:
                self._process_cap_exit()
            except Exception as e:
                log.warning("cap_exit: %s", e)
            try:
                self._process_dood_exit()
            except Exception as e:
                log.warning("dood_exit: %s", e)
            try:
                self._process_aixbt_exit()
            except Exception as e:
                log.warning("aixbt_exit: %s", e)
            try:
                self._process_shallow_mae()
            except Exception as e:
                log.warning("shallow_mae: %s", e)
            try:
                self._process_soft_peak_mae()
            except Exception as e:
                log.warning("soft_peak_mae: %s", e)
            try:
                self._process_ct_shape()
            except Exception as e:
                log.warning("ct_shape: %s", e)
            try:
                self._process_div_exit()
            except Exception as e:
                log.warning("div_exit: %s", e)
        if bool(self.cfg.trend_dir_enabled) or self._day_flow_on():
            try:
                self._refresh_trend_closes(light=True)
            except Exception as e:
                log.warning("trend/day_flow closes: %s", e)
        if bool(self.cfg.trend_dir_enabled):
            try:
                self._regime_now(day_str, light=True)
            except Exception as e:
                log.warning("regime: %s", e)
                self._regime_ok = False

        # max-hold safety — MAX_HOLD_OFF_SEC (0) = time-flat DISABLED
        hold_sec = float(self.cfg.max_hold_sec)
        if hold_sec > 0:
            aged = [
                leg
                for leg in self.state.open_legs
                if time.time() - float(leg.get("opened_ts") or 0) >= hold_sec
            ]
            if aged:
                self._flatten_legs(aged, "max_hold")

        session = self._session_key(now)
        # Flatten due boards BEFORE wait_funds / wait_hedge so equity blips cannot skip exits
        if session and self.state.open_legs:
            self._flatten_same_hour_stale(session)
        if session:
            self._resolve_due_shadows(session)

        # Full book ≥3/4 losing → flatten + day stop (BJ 0:00 reset)
        board_px = None
        if board is not None:
            try:
                board_px = {
                    str(k): float(v)
                    for k, v in dict((board.get("px") or {})).items()
                    if v is not None
                }
            except Exception:
                board_px = None
        fullbook_reason = self._maybe_fullbook_loss_circuit(px_map=board_px)

        # Refresh after flatten 鈥?freed margin must count toward this window's sizing.
        # A fresh pre-hour snapshot already includes that equity when legs did not change.
        if not self.cfg.dry_run and not (
            prep is not None and len(self.state.open_legs) == prep_legs
        ):
            eq = self._equity()
            avail = self._avail_usdt()
        if float(eq) > 0 and str(self.state.day_key or ""):
            self.state.day_mark_eq = float(eq)

        cool_blocked, past5 = self._cool_blocked()
        consec_blocked, consec_until = self._consec_cool_blocked(now.timestamp())
        day_melt_blocked, day_melt_reason = self._day_melt_blocked(eq, now)
        # Recompute after flatten/equity refresh (day roll already ran at tick start)
        if not loss_streak_reason:
            loss_streak_reason = self._loss_streak_blocked()
        # Flatten as soon as loss-streak arms 鈥?don't wait for board picks
        if loss_streak_reason and bool(self.cfg.loss_day_streak_flat) and self.state.open_legs:
            n_flat = self._flatten_session_legs("loss_day_streak_flat")
            if n_flat:
                log.warning(
                    "LOSS-DAY STREAK early flatten closed=%s remain=%s",
                    n_flat,
                    len(self.state.open_legs),
                )
                if not self.cfg.dry_run:
                    eq = self._equity()
                    avail = self._avail_usdt()
                if float(eq) > 0:
                    self.state.day_mark_eq = float(eq)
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
            "close_resolve_n": len(self.state.close_resolve_pending or {}),
            "consec_sl_enabled": bool(self.cfg.consec_sl_enabled),
            "consec_sl_cap": int(self.cfg.consec_sl_cap or 0),
            "consec_sl_cool_sec": float(self.cfg.consec_sl_cool_sec or 0),
            "consec_sl_flat": bool(self.cfg.consec_sl_flat),
            "consec_sl_streak": int(self.state.consec_sl_streak or 0),
            "consec_sl_cool_until": round(float(self.state.consec_sl_cool_until or 0), 1),
            "consec_sl_cool_blocked": bool(consec_blocked),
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
            "daily_loss_enabled": bool(self.cfg.daily_loss_enabled),
            "daily_loss_frac": float(self.cfg.daily_loss_frac or 0),
            "daily_loss_cross_day": bool(self.cfg.daily_loss_cross_day),
            "day_start_eq": round(float(self.state.day_start_eq or 0), 4),
            "day_peak_eq": round(float(self.state.day_peak_eq or 0), 4),
            "day_melted": bool(self.state.day_melted),
            "day_melt_unfreeze_n": int(self.state.day_melt_unfreeze_n or 0),
            "day_melt_blocked": bool(day_melt_blocked),
            "regime": str(self.state.last_regime or ""),
            "loss_day_streak": int(self.state.loss_day_streak or 0),
            "day_sl_count": int(self.state.day_sl_count or 0),
            "soft_armed": bool(self._soft_armed()),
            "trend_dir_enabled": bool(self.cfg.trend_dir_enabled),
            "loss_streak_blocked": bool(loss_streak_reason),
            "fullbook_loss_enabled": bool(self.cfg.fullbook_loss_enabled),
            "fullbook_loss_frac": float(self.cfg.fullbook_loss_frac or 0),
            "fullbook_loss_hold_sec": float(self.cfg.fullbook_loss_hold_sec or 0),
            "fullbook_loss_since": round(float(self.state.fullbook_loss_since or 0), 1),
            "fullbook_loss_blocked": bool(self.state.fullbook_loss_blocked),
            "fullbook_loss_reason": fullbook_reason,
            "recommend": str(getattr(self.cfg, "recommend_path", "") or ""),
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

        if not bool(getattr(self, "_entries_armed", False)):
            out.update(
                {
                    "action": "wait_freeze",
                    "reason": "startup_wait_freeze",
                    "legs": self.state.open_legs,
                    "freeze_kind": str((self._rank_freeze or {}).get("kind") or ""),
                }
            )
            self.state.last_action = "wait_freeze"
            self._commit(out)
            return out

        # Last-N block: hard skip opens unless require_live soft gate is on.
        # NOTE: do NOT early-return on fill_ok_after here — must still snap/upgrade
        # hour freeze (BJ open flat + 30s wait would otherwise skip :00 freeze).
        # Clock may have crossed the hour during equity/sync. Last-480s follows
        # the clock now, so a tick that started in minute 52–59 can still open
        # once this hour has begun.
        now_live = datetime.now(BJ)
        if now_live.strftime("%Y-%m-%d %H") != now.strftime("%Y-%m-%d %H"):
            log.info(
                "entry clock %s -> %s",
                now.strftime("%Y-%m-%d %H:%M:%S"),
                now_live.strftime("%Y-%m-%d %H:%M:%S"),
            )
            now = now_live
            session = self._session_key(now)
            out["ts_bj"] = now.strftime("%Y-%m-%d %H:%M:%S")
            out["session"] = session
            if now.strftime("%Y-%m-%d") != str(self.state.day_key or ""):
                loss_streak_reason = self._ensure_bj_day(eq, now)
        in_block_last = self._entry_block_last_active(now)
        freeze_ready_now = False
        soft_block_last = bool(
            getattr(self.cfg, "entry_block_last_require_live", False)
        ) and int(getattr(self.cfg, "entry_block_last_sec", 0) or 0) > 0
        self._tick_live_top_n_short = None
        self._tick_live_top_n_long = None
        if in_block_last:
            hk_blk, _ = _bj_hour_open_ms()
            fr_blk = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
            need_1h_blk = bool(getattr(self.cfg, "board_rank_1h", False))
            freeze_ready_now = (
                (not bool(self.cfg.board_freeze_hour))
                or (
                    self._rank_freeze_key == hk_blk
                    and bool(fr_blk.get("rets"))
                    and (
                        str(fr_blk.get("kind") or "") == "1h"
                        if need_1h_blk
                        else str(fr_blk.get("kind") or "") == "ticker"
                    )
                )
            )
            if freeze_ready_now and not soft_block_last:
                bl = int(getattr(self.cfg, "entry_block_last_sec", 0) or 0)
                reason = f"entry_block_last={bl}s"
                out.update(
                    {
                        "action": "wait_block_last",
                        "reason": reason,
                        "legs": self.state.open_legs,
                        "entry_block_last_sec": bl,
                        "freeze_kind": str(fr_blk.get("kind") or ""),
                    }
                )
                self.state.last_action = "wait_block_last"
                log.info("ENTRY BLOCK LAST skip opens %s", reason)
                self._commit(out)
                return out
            # soft_block_last: fall through; freeze picks filtered vs live TopN later
            # else (freeze not ready): fall through to finish this hour freeze upgrade

        # Block new entries before board snap when loss-streak armed (flat already done early)
        # Exception: last-N + freeze still pending 鈫?allow snap/upgrade below, opens stay blocked.
        if loss_streak_reason and not (in_block_last and not freeze_ready_now):
            out.update(
                {
                    "action": "loss_day_streak_skip",
                    "reason": loss_streak_reason,
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "loss_day_streak_skip"
            log.warning("LOSS-DAY STREAK skip entries %s", loss_streak_reason)
            self._commit(out)
            return out

        if (fullbook_reason or bool(self.state.fullbook_loss_blocked)) and not (
            in_block_last and not freeze_ready_now
        ):
            out.update(
                {
                    "action": "fullbook_loss_skip",
                    "reason": fullbook_reason or "fullbook_loss_blocked",
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "fullbook_loss_skip"
            self._commit(out)
            return out

        # Fail-closed: never treat missing MA history as range (would open both sides).
        if (
            bool(self.cfg.trend_dir_enabled)
            and not bool(self._regime_ok)
            and not (in_block_last and not freeze_ready_now)
        ):
            out.update(
                {
                    "action": "regime_wait",
                    "reason": "trend_data_insufficient",
                    "regime": str(self.state.last_regime or ""),
                    "trend_inst": str(self.cfg.trend_inst or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "regime_wait"
            log.warning(
                "REGIME WAIT entries blocked (inst=%s last=%s)",
                self.cfg.trend_inst,
                self.state.last_regime or "",
            )
            self._commit(out)
            return out

        # Enter (shared board from multi runner avoids N脳 full-ticker latency).
        # Last-N block still allows finishing *this* hour's freeze if tip was late
        # (:00 open already exists since hour start 鈥?NOT next hour's 1H).
        # Opens stay blocked below until :00.
        board_supplied = board is not None
        if board is None:
            board = self._board_from_sticky_freeze()
            if board is None:
                board = self._snap_board()
        board = self._entry_board(board)
        if bool(self.cfg.board_freeze_hour):
            hk, _ = _bj_hour_open_ms()
            fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
            fr_kind = str(fr.get("kind") or "")
            need_1h = bool(getattr(self.cfg, "board_rank_1h", False))
            if (
                self._rank_freeze_key != hk
                or not fr.get("rets")
                or (need_1h and fr_kind != "1h")
                or ((not need_1h) and fr_kind != "ticker")
            ):
                if need_1h and not board_supplied:
                    # Multi runner kicks bg once after shared snap; skip N脳 kicks.
                    try:
                        _, hour_ts = _bj_hour_open_ms()
                        self._rank_open_nh_1h_ensure_bg(hour_ts)
                    except Exception:
                        pass
                out.update(
                    {
                        "action": "wait_freeze",
                        "reason": (
                            "wait_1h_rank"
                            if need_1h
                            else "no_hour_freeze_yet"
                        ),
                        "legs": self.state.open_legs,
                        "freeze_kind": fr_kind or ("pending_1h" if need_1h else "pending"),
                    }
                )
                self.state.last_action = "wait_freeze"
                self._commit(out)
                return out

        # Freeze is in. Re-read the clock so bj01 hour and last-480s are not
        # the sample from tick start (that sample skipped 00:00 opens).
        now_live = datetime.now(BJ)
        if now_live.strftime("%Y-%m-%d %H") != tick_started.strftime("%Y-%m-%d %H"):
            log.info(
                "entry clock after freeze %s -> %s",
                tick_started.strftime("%Y-%m-%d %H:%M:%S"),
                now_live.strftime("%Y-%m-%d %H:%M:%S"),
            )
        now = now_live
        session = self._session_key(now)
        out["ts_bj"] = now.strftime("%Y-%m-%d %H:%M:%S")
        out["session"] = session
        if now.strftime("%Y-%m-%d") != str(self.state.day_key or ""):
            loss_streak_reason = self._ensure_bj_day(eq, now)
        if session is None:
            out.update({"action": "idle", "reason": "outside_entry_window"})
            self.state.last_action = "idle"
            self._commit(out)
            return out
        in_block_last = self._entry_block_last_active(now)

        # Last N sec of hour: hard manage-only unless soft live-TopN gate.
        if in_block_last and not soft_block_last:
            bl = int(getattr(self.cfg, "entry_block_last_sec", 0) or 0)
            reason = f"entry_block_last={bl}s"
            out.update(
                {
                    "action": "wait_block_last",
                    "reason": reason,
                    "legs": self.state.open_legs,
                    "entry_block_last_sec": bl,
                    "freeze_kind": str((self._rank_freeze or {}).get("kind") or ""),
                }
            )
            self.state.last_action = "wait_block_last"
            log.info("ENTRY BLOCK LAST skip opens %s", reason)
            self._commit(out)
            return out
        in_block_last = bool(in_block_last or self._entry_block_last_active(now))

        # BT fill_ok_after: after exits wait poll_sec — block opens only (freeze already done)
        refill_blocked, refill_until = self._fills_ok_blocked(now.timestamp())
        if refill_blocked:
            wait_s = max(0.0, float(refill_until) - float(now.timestamp()))
            out.update(
                {
                    "action": "wait_refill",
                    "reason": f"fill_ok_after wait={wait_s:.0f}s",
                    "fills_ok_after": round(float(refill_until), 1),
                    "legs": self.state.open_legs,
                    "freeze_kind": str((self._rank_freeze or {}).get("kind") or ""),
                }
            )
            self.state.last_action = "wait_refill"
            self._commit(out)
            return out

        if loss_streak_reason:
            out.update(
                {
                    "action": "loss_day_streak_skip",
                    "reason": loss_streak_reason,
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "loss_day_streak_skip"
            log.warning("LOSS-DAY STREAK skip entries %s", loss_streak_reason)
            self._commit(out)
            return out

        if fullbook_reason or bool(self.state.fullbook_loss_blocked):
            out.update(
                {
                    "action": "fullbook_loss_skip",
                    "reason": fullbook_reason or "fullbook_loss_blocked",
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "fullbook_loss_skip"
            self._commit(out)
            return out

        if bool(self.cfg.trend_dir_enabled) and not bool(self._regime_ok):
            out.update(
                {
                    "action": "regime_wait",
                    "reason": "trend_data_insufficient",
                    "regime": str(self.state.last_regime or ""),
                    "trend_inst": str(self.cfg.trend_inst or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "regime_wait"
            log.warning(
                "REGIME WAIT entries blocked (inst=%s last=%s)",
                self.cfg.trend_inst,
                self.state.last_regime or "",
            )
            self._commit(out)
            return out

        if self._daily_sl_cap_blocked():
            out.update(
                {
                    "action": "skip",
                    "reason": f"daily_sl_cap day_sl={int(self.state.day_sl_count or 0)}",
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "skip"
            self._commit(out)
            return out

        # Entry path priority (do not reorder — ledger / BT do_fills parity):
        # 0) bj01_rev 打板基线：仅 BJ 0/1 点开仓（独占，跳过 freeze/day_flow）
        # 1) ugs/ugl/ull/uls freeze board (ugl/ull/ugl_dom 才写 side=long 并开多)
        # 2) major_up_thr_no_entry → 当天停开（基线；侧向保持空）
        # 3) major_up_flip_long → 涨过日开就停开：不写多、不下多单、跳过 day_flow
        # 4) else day_flow / default board（基线在多阈值上到不了「写成多」）
        day_key = now.strftime("%Y-%m-%d")
        bj01_early = False
        bj01_pick_jobs: list[tuple[str, int, list]] = []
        if self._bj01_rev_on():
            bj_h = int(now.strftime("%H"))
            hours = self._bj01_hours()
            wave_key = f"{day_key}:{bj_h}"
            done = set(self.state.bj01_waves_done or [])
            if bj_h not in hours:
                out.update(
                    {
                        "action": "hold",
                        "reason": f"bj01_hour={bj_h}",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "hold"
                self._commit(out)
                return out
            if wave_key in done:
                out.update(
                    {
                        "action": "hold",
                        "reason": f"bj01_wave_done={wave_key}",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "hold"
                self._commit(out)
                return out
            if (
                bool(getattr(self.cfg, "bj01_skip_h1_after_h0_long_div", False))
                and bj_h == 1
                and day_key in set(self.state.bj01_h0_long_div_days or [])
            ):
                done.add(wave_key)
                self.state.bj01_waves_done = sorted(done)[-48:]
                out.update(
                    {
                        "action": "skip",
                        "reason": "bj01_skip_h1_h0div",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "skip"
                self._commit(out)
                return out
            # Prefer 1H freeze board for parity with BT open-Nh.
            bj_board = board
            hk, _ = _bj_hour_open_ms()
            fr = self._rank_freeze if isinstance(self._rank_freeze, dict) else {}
            if (
                self._rank_freeze_key == hk
                and str(fr.get("kind") or "") == "1h"
                and isinstance(fr.get("rets"), dict)
                and len(fr.get("rets") or {}) >= 8
            ):
                try:
                    hts = int((board or {}).get("hour_ts") or 0)
                except Exception:
                    hts = 0
                if hts <= 0:
                    try:
                        hts = int(_bj_hour_open_ms()[1])
                    except Exception:
                        hts = 0
                bj_board = {
                    "rets": dict(fr.get("rets") or {}),
                    "vols": dict(fr.get("vols") or {}),
                    "px": dict(fr.get("px") or (board or {}).get("px") or {}),
                    "hour_ts": hts,
                }
            elif not _board_is_final_1h(board):
                out.update(
                    {
                        "action": "wait_freeze",
                        "reason": "bj01_wait_1h_board",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "wait_freeze"
                self._commit(out)
                return out
            if shared_entry is not None:
                self._shared_entry_picks = True
                raw_jobs = list(shared_entry.get("jobs") or [])
                jobs = []
                for side, cap, picks in raw_jobs:
                    rows = [
                        (str(i), float(p), float(r))
                        for i, p, r in (picks or [])
                    ]
                    if rows:
                        jobs.append((str(side), int(cap), rows))
                skip_r = shared_entry.get("skip")
                n_long = sum(len(sp) for s, _c, sp in jobs if s == "long")
                n_short = sum(len(sp) for s, _c, sp in jobs if s == "short")
                if n_long >= n_short and n_long > 0:
                    self.state.hedge_flow_side = "long"
                elif n_short > 0:
                    self.state.hedge_flow_side = "short"
                log.info(
                    "shared entry use account=%s picks=%d skip=%s",
                    self.cfg.account_id or "default",
                    n_long + n_short,
                    skip_r or "-",
                )
            else:
                peers = list(getattr(self, "_entry_prep_peers", None) or [])
                if len(peers) > 1:
                    # Do not solo-pick / mark wave done — that desyncs the book
                    # (19:00 D_czd SOXL-only then BrokenBarrier for the rest).
                    # Peers must be set on every account, not only traders[0];
                    # otherwise followers skip+mark when freeze is late.
                    out.update(
                        {
                            "action": "wait_shared_entry",
                            "reason": "wait_shared_entry",
                            "legs": self.state.open_legs,
                        }
                    )
                    self.state.last_action = "wait_shared_entry"
                    self._commit(out)
                    return out
                jobs, skip_r = self._bj01_build_pick_jobs(bj_board or {})
            # Mark wave attempted even if empty (BT marks wave done before enter).
            done.add(wave_key)
            self.state.bj01_waves_done = sorted(done)[-48:]
            if skip_r or not jobs:
                out.update(
                    {
                        "action": "skip",
                        "reason": skip_r or "bj01_empty",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "skip"
                self._commit(out)
                return out
            bj01_early = True
            # Shared plan is D-sided; invert accounts flip fill side here once.
            bj01_pick_jobs = self._apply_bj01_invert_jobs(jobs)

        def _want_freeze_mode() -> str:
            # Exclusive kind from f_major_up (synced at config load).
            k = str(getattr(self.cfg, "major_up_policy", "") or "").strip().lower()
            if k in {"ugs", "ugl", "ull", "uls", "ugl_dom"}:
                return k
            return ""

        freeze_mode = ""
        want_mode = "" if bj01_early else _want_freeze_mode()
        ugl_dom_hour_block = False
        if want_mode:
            hk, _ = _bj_hour_open_ms()
            # ugl_dom: prior non-dominate only blocks THIS hour; next hour rechecks.
            if (
                want_mode == "ugl_dom"
                and str(self.state.day_up_dom_ok or "") == "block"
                and str(getattr(self.state, "day_up_dom_hour", "") or "") == hk
            ):
                ugl_dom_hour_block = True
            elif (
                str(self.state.day_up_freeze_day or "") == day_key
                and str(self.state.day_up_freeze_mode or "") == want_mode
                and isinstance(self.state.day_up_freeze_rets, dict)
                and len(self.state.day_up_freeze_rets) >= 8
                and (
                    want_mode != "ugl_dom"
                    or str(self.state.day_up_dom_ok or "") in {"long", "short"}
                )
            ):
                freeze_mode = want_mode
            elif want_mode and not ugl_dom_hour_block:
                # New hour after a block → clear so dominate can run again.
                if (
                    want_mode == "ugl_dom"
                    and str(self.state.day_up_dom_ok or "") == "block"
                ):
                    self.state.day_up_dom_ok = ""
                    self.state.day_up_dom_hour = ""
                    # Old sticky thr_no_entry from ugl_dom block must not linger.
                    if str(self.state.thr_no_entry_day or "") == day_key:
                        self.state.thr_no_entry_day = ""
                thr = float(self.cfg.day_flow_btc_thr or 0) or 0.005
                btc_r, eth_r, sol_r = self._majors_day_rets(day_key)
                if majors_thr_long(btc_r, eth_r, thr, sol_ret=sol_r):
                    # Prefer hour sticky 1H open-Nh freeze (BT board_for_fill),
                    # not ticker provisional rets.
                    rets: dict[str, float] = {}
                    vols: dict[str, float] = {}
                    need_1h = bool(
                        getattr(self.cfg, "board_rank_1h", False)
                    )
                    fr = (
                        self._rank_freeze
                        if isinstance(self._rank_freeze, dict)
                        else {}
                    )
                    if (
                        need_1h
                        and self._rank_freeze_key == hk
                        and str(fr.get("kind") or "") == "1h"
                        and isinstance(fr.get("rets"), dict)
                        and len(fr.get("rets") or {}) >= 8
                    ):
                        rets = {
                            str(k): float(v)
                            for k, v in dict(fr.get("rets") or {}).items()
                            if v is not None
                        }
                        vols = {
                            str(k): float(v)
                            for k, v in dict(fr.get("vols") or {}).items()
                            if v is not None
                        }
                    elif _board_is_final_1h(board):
                        rets = dict((board or {}).get("rets") or {})
                        vols = {
                            str(k): float(v)
                            for k, v in dict((board or {}).get("vols") or {}).items()
                            if v is not None
                        }
                    else:
                        # Wait for 1H open-Nh — do not freeze ticker provisional.
                        rets = {}
                    if len(rets) >= 8:
                        if want_mode == "ugl_dom":
                            from okxuai.f_major_up.dominate import (
                                freeze_board_side,
                                gainer_long_dominates,
                                pick_amp,
                            )

                            frozen_probe = {
                                "rets": rets,
                                "vols": vols,
                                "px": dict((board or {}).get("px") or {}),
                            }
                            pl = self._pick_board(frozen_probe, long_board=True)
                            ps = self._pick_board(frozen_probe, long_board=False)
                            n_l, n_s = len(pl), len(ps)
                            amp_l = pick_amp(pl)
                            amp_s = pick_amp(ps)
                            amp_ratio = float(
                                getattr(self.cfg, "dom_amp_ratio", 1.0) or 1.0
                            )
                            count_margin = int(
                                getattr(self.cfg, "dom_count_margin", 0) or 0
                            )
                            bidir = bool(
                                getattr(self.cfg, "dom_bidirectional", False)
                            )
                            side: str | None = None
                            if bidir:
                                side = freeze_board_side(
                                    n_l,
                                    amp_l,
                                    n_s,
                                    amp_s,
                                    amp_ratio=amp_ratio,
                                )
                            elif gainer_long_dominates(
                                n_l,
                                amp_l,
                                n_s,
                                amp_s,
                                amp_ratio=amp_ratio,
                                count_margin=count_margin,
                            ):
                                side = "long"
                            if side in {"long", "short"}:
                                self.state.day_up_freeze_day = day_key
                                self.state.day_up_freeze_mode = want_mode
                                self.state.day_up_freeze_rets = rets
                                self.state.day_up_freeze_vols = vols
                                self.state.day_up_dom_ok = side
                                self.state.day_up_dom_hour = hk
                                self.state.hedge_flow_side = side
                                freeze_mode = want_mode
                                log.info(
                                    "ugl_dom dominate day=%s hour=%s side=%s long=%d/%.4f short=%d/%.4f amp_ratio=%.2f bidir=%s count_margin=%d",
                                    day_key,
                                    hk,
                                    side,
                                    n_l,
                                    amp_l,
                                    n_s,
                                    amp_s,
                                    amp_ratio,
                                    bidir,
                                    count_margin,
                                )
                            else:
                                self.state.day_up_dom_ok = "block"
                                self.state.day_up_dom_hour = hk
                                ugl_dom_hour_block = True
                                log.info(
                                    "ugl_dom block hour=%s long=%d/%.4f short=%d/%.4f amp_ratio=%.2f bidir=%s count_margin=%d (recheck next hour)",
                                    hk,
                                    n_l,
                                    amp_l,
                                    n_s,
                                    amp_s,
                                    amp_ratio,
                                    bidir,
                                    count_margin,
                                )
                        else:
                            self.state.day_up_freeze_day = day_key
                            self.state.day_up_freeze_mode = want_mode
                            self.state.day_up_freeze_rets = rets
                            self.state.day_up_freeze_vols = vols
                            freeze_mode = want_mode
                            if want_mode in {"ugl", "ull"}:
                                self.state.hedge_flow_side = "long"
                            log.info(
                                "%s freeze day=%s n_rets=%d thr=%.4f src=%s",
                                want_mode,
                                day_key,
                                len(rets),
                                thr,
                                "rank_1h"
                                if str(fr.get("kind") or "") == "1h"
                                else (
                                    "board_1h"
                                    if _board_is_final_1h(board)
                                    else "board"
                                ),
                            )
            if freeze_mode in {"ugl", "ull"}:
                self.state.hedge_flow_side = "long"
            elif freeze_mode == "ugl_dom":
                # Keep side from dominate (long or short); do not force long.
                dom = str(self.state.day_up_dom_ok or "")
                if dom in {"long", "short"}:
                    self.state.hedge_flow_side = dom

        # 基线：达标涨后不开（无 freeze 时）。ugl_dom 失败只挡本小时，不进这条。
        # 打板基线 bj01 独占开仓，不吃 thr_no_entry / flip-long。
        thr_no_entry = False
        if (
            (not bj01_early)
            and (not freeze_mode)
            and bool(getattr(self.cfg, "major_up_thr_no_entry", False))
        ):
            if str(self.state.thr_no_entry_day or "") == day_key:
                thr_no_entry = True
            else:
                thr = float(self.cfg.day_flow_btc_thr or 0) or 0.005
                btc_r, eth_r, sol_r = self._majors_day_rets(day_key)
                if majors_thr_long(btc_r, eth_r, thr, sol_ret=sol_r):
                    self.state.thr_no_entry_day = day_key
                    thr_no_entry = True
                    log.info(
                        "major_up_thr_no_entry armed day=%s thr=%.4f",
                        day_key,
                        thr,
                    )

        ugs_early = freeze_mode == "ugs"
        ugl_early = freeze_mode == "ugl" or (
            freeze_mode == "ugl_dom"
            and str(self.state.day_up_dom_ok or "") == "long"
        )
        ull_early = freeze_mode == "ull"
        uls_early = freeze_mode == "uls" or (
            freeze_mode == "ugl_dom"
            and str(self.state.day_up_dom_ok or "") == "short"
        )
        freeze_early = bool(freeze_mode)

        if thr_no_entry:
            out.update(
                {
                    "action": "skip",
                    "reason": "major_up_thr_no_entry",
                    "hedge_side": str(self.state.hedge_flow_side or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "skip"
            self._commit(out)
            return out

        if ugl_dom_hour_block:
            out.update(
                {
                    "action": "skip",
                    "reason": "ugl_dom_not_dominate",
                    "hedge_side": str(self.state.hedge_flow_side or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "skip"
            self._commit(out)
            return out

        # 涨过日开、多阈值还没接管：停开。不写 side=long，不下多单。
        flip_long_halt = False
        if (
            (not bj01_early)
            and (not freeze_early)
            and bool(getattr(self.cfg, "major_up_flip_long", False))
            and self._bt_shorts_blocked_majors_only(day_key)
        ):
            btc_ok = True
            min_btc = float(getattr(self.cfg, "major_flip_long_min_btc", 0) or 0)
            if min_btc > 0:
                btc_r, _, _ = self._majors_day_rets(day_key)
                if btc_r is None or float(btc_r) <= min_btc:
                    btc_ok = False
                    log.info("major_flip_long skip (btc day_ret<=%.4f)", min_btc)
            if btc_ok:
                flip_long_halt = True
                log.info(
                    "major_flip_long halt (no long order, side stays %s)",
                    self.state.hedge_flow_side or "empty",
                )

        # hedge_day_open side sticky-update only when not in freeze / flip stub.
        day_jobs: list[tuple[str, int]] = []
        if ugs_early or uls_early:
            # ugs: 涨幅榜开空；uls: 跌幅榜开空 — 都不写 hedge side
            day_jobs = [("short", max(1, int(self.cfg.max_slots)))]
        elif ugl_early or ull_early:
            day_jobs = [("long", max(1, int(self.cfg.max_slots)))]
        elif flip_long_halt:
            out.update(
                {
                    "action": "skip",
                    "reason": "major_flip_long_no_chase",
                    "hedge_side": str(self.state.hedge_flow_side or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "skip"
            self._commit(out)
            return out
        elif self._day_flow_on():
            try:
                day_jobs = self._day_flow_jobs(day_str)
            except Exception as e:
                log.warning("day_flow jobs: %s", e)
                day_jobs = []

        if self._tight_block_entries():
            out.update(
                {
                    "action": "skip",
                    "reason": (
                        f"{freeze_mode}_tight"
                        if freeze_early
                        else "day_regime_tight_block"
                    ),
                    "hedge_side": str(self.state.hedge_flow_side or ""),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "skip"
            if freeze_early:
                log.info(
                    "%s tight-block (side=%s)",
                    freeze_mode,
                    self.state.hedge_flow_side or "empty",
                )
            self._commit(out)
            return out

        pick_jobs: list[tuple[str, int, list[tuple[str, float, float]]]] = []
        if bj01_early:
            hk_div, hour_ts_div = _bj_hour_open_ms(now)
            # Shared multi-account plan: trust leader jobs. Re-filtering here
            # (5× div_entry HTTP) is what broke the fire barrier at 12:00.
            if bool(getattr(self, "_shared_entry_picks", False)):
                pick_jobs = list(bj01_pick_jobs)
                se = shared_entry if isinstance(shared_entry, dict) else {}
                log.info(
                    "div_entry use shared plan hour=%s picks=%d pre=%s invert=%d",
                    hk_div,
                    sum(len(sp or []) for _s, _c, sp in pick_jobs),
                    bool(
                        se.get("div_entry_pre")
                        or (self._thin_pre or {}).get("div_entry_pre")
                    ),
                    1 if bool(getattr(self.cfg, "bj01_invert_entry", False)) else 0,
                )
            else:
                # Solo: prefer thin-prep div_entry (asof=hour open).
                if not self._thin_div_entry_ready(int(hour_ts_div), board):
                    deadline = time.time() + 1.0
                    while time.time() < deadline:
                        if self._thin_div_entry_ready(int(hour_ts_div), board):
                            break
                        if not self._thin_pre_running:
                            break
                        time.sleep(0.02)
                if self._thin_div_entry_ready(int(hour_ts_div), board):
                    pick_jobs = list(bj01_pick_jobs)
                    log.info(
                        "div_entry use thin pre hour=%s skip=%s invert=%d",
                        hk_div,
                        len((self._thin_pre or {}).get("div_entry_skip") or []),
                        1 if bool(getattr(self.cfg, "bj01_invert_entry", False)) else 0,
                    )
                else:
                    hit_names = self._thin_pre_hit(board)
                    if hit_names is not None:
                        pick_jobs = list(bj01_pick_jobs)
                        log.info(
                            "div_entry thin names hour=%s (pre still warming) invert=%d",
                            hk_div,
                            1
                            if bool(getattr(self.cfg, "bj01_invert_entry", False))
                            else 0,
                        )
                    else:
                        # Fallback: live fill-time filter (BT try_enter parity).
                        filtered_bj, skipped = self._div_entry_filter_jobs(
                            [
                                (str(s), int(c), list(sp or []))
                                for s, c, sp in (bj01_pick_jobs or [])
                            ],
                            asof_ms=int(time.time() * 1000),
                            skip_loose=False,
                        )
                        for key in skipped:
                            try:
                                side_s, inst_s = key.split("|", 1)
                            except Exception:
                                side_s, inst_s = "", key
                            log.info(
                                "div_entry skip %s side=%s (bj01)", inst_s, side_s
                            )
                        pick_jobs = [
                            (
                                str(s),
                                int(c),
                                [(str(a), float(b), float(d)) for a, b, d in sp],
                            )
                            for s, c, sp in filtered_bj
                        ]
            picks = [x for _s, _c, sp in pick_jobs for x in sp]
            if not picks:
                out.update(
                    {
                        "action": "skip",
                        "reason": "bj01_div_entry_empty",
                        "legs": self.state.open_legs,
                    }
                )
                self.state.last_action = "skip"
                self._commit(out)
                return out
        elif freeze_early:
            frozen = {
                "rets": dict(self.state.day_up_freeze_rets or {}),
                "vols": dict(self.state.day_up_freeze_vols or {}),
                "px": dict((board or {}).get("px") or {}),
                "hour_ts": int((board or {}).get("hour_ts") or 0),
            }
            long_board = freeze_mode in {"ugs", "ugl"}
            entry_side = "short" if freeze_mode in {"ugs", "uls"} else "long"
            if freeze_mode == "ugl_dom":
                dom = str(self.state.day_up_dom_ok or "")
                if dom == "short":
                    long_board = False
                    entry_side = "short"
                else:
                    long_board = True
                    entry_side = "long"
            elif freeze_mode == "ull":
                long_board = False
                entry_side = "long"
            side_picks = self._pick_board(
                frozen, long_board=long_board, entry_side=entry_side
            )
            filtered = []
            for row in side_picks:
                inst = str(row[0] if row else "")
                if inst and self._div_entry_blocked(inst, entry_side):
                    log.info(
                        "div_entry skip %s side=%s (%s)", inst, entry_side, freeze_mode
                    )
                    continue
                filtered.append(row)
            pick_jobs.append(
                (entry_side, max(1, int(self.cfg.max_slots)), filtered)
            )
            picks = list(filtered)
            if not filtered:
                out.update(
                    {
                        "action": "skip",
                        "reason": f"{freeze_mode}_empty",
                        "n_elig": len(frozen.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                self._commit(out)
                return out
        elif self._day_flow_on():
            jobs = day_jobs
            for side, cap in jobs:
                if side == "short" and self._shorts_blocked_by_major(day_key):
                    log.info("day_flow skip short (major_up block)")
                    continue
                side_picks = self._pick_board(
                    board, long_board=(side == "long"), entry_side=side
                )
                filtered = []
                for row in side_picks:
                    inst = str(row[0] if row else "")
                    if inst and self._div_entry_blocked(inst, side):
                        log.info("div_entry skip %s side=%s", inst, side)
                        continue
                    filtered.append(row)
                pick_jobs.append((side, int(cap), filtered))
            picks = [x for _s, _c, sp in pick_jobs for x in sp]
            if not jobs:
                out.update(
                    {
                        "action": "skip",
                        "reason": "day_flow_block",
                        "n_elig": len(board.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                self._commit(out)
                return out
            if not picks:
                out.update(
                    {
                        "action": "skip",
                        "reason": "no_qualified_day_flow_board",
                        "n_elig": len(board.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                self._commit(out)
                return out
        elif bool(self.cfg.trend_dir_enabled):
            regime = str(
                self.state.last_regime
                or self._regime_now(now.strftime("%Y-%m-%d"), light=True)
                or ""
            )
            jobs = dir_side_jobs(
                regime,
                bull_mode=str(self.cfg.trend_bull_mode or "long"),
                max_slots=max(1, int(self.cfg.max_slots)),
            )
            for side, cap in jobs:
                side_picks = self._pick_board(
                    board, long_board=(side == "long"), entry_side=side
                )
                pick_jobs.append((side, int(cap), side_picks))
            picks = [x for _s, _c, sp in pick_jobs for x in sp]
            if not jobs:
                out.update(
                    {
                        "action": "skip",
                        "reason": f"regime_block regime={regime}",
                        "n_elig": len(board.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                self._commit(out)
                return out
            if not picks:
                out.update(
                    {
                        "action": "skip",
                        "reason": "no_qualified_board",
                        "n_elig": len(board.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                self._commit(out)
                return out
        else:
            # TopN first. Walk-down only when cfg.walk_down_fill allows AND free
            # slots exist but TopN has zero unheld names (true refill miss).
            # Do NOT force walk_down=True 鈥?that opens freeze ranks outside TopN
            # even when recommend walk_down_fill=false (user sees 鈥滀笉鍦ㄥ喕姒淭op5杩樺紑鈥?.
            free_guess = max(0, max(1, int(self.cfg.max_slots)) - len(self.state.open_legs))
            picks = self._pick_shorts(board)
            held_pre = {str(x.get("inst_id")) for x in self.state.open_legs}
            unheld_n = sum(1 for i, _, _ in picks if i not in held_pre)
            if (
                bool(self.cfg.anytime_board)
                and bool(self.cfg.walk_down_fill)
                and free_guess > 0
                and unheld_n == 0
            ):
                tn = max(1, int(self.cfg.top_n))
                wide = self._pick_shorts(
                    board,
                    max_picks=max(tn, free_guess + len(held_pre) + 8),
                    walk_down=True,
                )
                log.info(
                    "refill walk-down free=%s top_unheld=0 wide_n=%s",
                    free_guess,
                    len(wide),
                )
                picks = wide
            elif (
                bool(self.cfg.anytime_board)
                and free_guess > 0
                and unheld_n == 0
                and not bool(self.cfg.walk_down_fill)
            ):
                log.info(
                    "refill skip walk-down (walk_down_fill=false) free=%s top_unheld=0",
                    free_guess,
                )
            pick_jobs = [("short", max(1, int(self.cfg.max_slots)), picks)]
            if not picks:
                out.update(
                    {
                        "action": "skip",
                        "reason": "no_qualified_losers",
                        "n_elig": len(board.get("rets") or {}),
                    }
                )
                self.state.last_action = "skip"
                if self._near_window_end(now):
                    self._mark_session_done(session)
                self._commit(out)
                return out

        # :52鈥?59 soft gate 鈥?freeze candidates must still be on live ticker TopN
        if in_block_last and soft_block_last:
            before_n = sum(len(sp) for _s, _c, sp in pick_jobs)
            new_jobs: list[tuple[str, int, list[tuple[str, float, float]]]] = []
            for side, cap, side_picks in pick_jobs:
                kept = self._filter_picks_block_last_live(
                    side_picks, long_board=(str(side) == "long")
                )
                new_jobs.append((side, cap, kept))
            pick_jobs = new_jobs
            picks = [x for _s, _c, sp in pick_jobs for x in sp]
            log.info(
                "block_last live-TopN filter picks %s鈫?s",
                before_n,
                len(picks),
            )
            if not picks:
                bl = int(getattr(self.cfg, "entry_block_last_sec", 0) or 0)
                out.update(
                    {
                        "action": "wait_block_last",
                        "reason": f"entry_block_last={bl}s_not_on_live_topn",
                        "legs": self.state.open_legs,
                        "entry_block_last_sec": bl,
                        "freeze_kind": str((self._rank_freeze or {}).get("kind") or ""),
                    }
                )
                self.state.last_action = "wait_block_last"
                self._commit(out)
                return out

        # Cool-off: skip live entry but shadow-track picks so past5 can roll forward
        if cool_blocked:
            shadow_legs = []
            for side, _cap, side_picks in pick_jobs:
                for inst, last, rr in side_picks:
                    sl_px = self._sl_px(last, inst, side)
                    tp_px = self._tp_px(last, inst, side) or 0.0
                    shadow_legs.append(
                        {
                            "inst_id": inst,
                            "entry": last,
                            "sl": sl_px,
                            "tp": tp_px,
                            "rank_ret": rr,
                            "session_key": session,
                            "side": side,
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

        if consec_blocked:
            side = str(getattr(self, "_consec_flat_side", "") or "")
            if bool(self.cfg.consec_sl_flat) and side and self.state.open_legs:
                n_flat = self._flatten_day_sl_losers(side, "consec_flat")
                if n_flat:
                    log.warning(
                        "CONSEC SL COOL retry flatten closed=%s remain=%s",
                        n_flat,
                        len(self.state.open_legs),
                    )
            out.update(
                {
                    "action": "consec_sl_cool",
                    "reason": (
                        f"consec_sl>={int(self.cfg.consec_sl_cap)} "
                        f"cool_until={consec_until:.0f}"
                    ),
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "consec_sl_cool"
            log.warning(
                "CONSEC SL COOL skip entries until=%.0f streak=%d flat_cfg=%s",
                consec_until,
                int(self.state.consec_sl_streak or 0),
                bool(self.cfg.consec_sl_flat),
            )
            self._commit(out)
            return out

        if day_melt_blocked:
            out.update(
                {
                    "action": "day_melt_skip",
                    "reason": day_melt_reason or "day_melt",
                    "legs": self.state.open_legs,
                }
            )
            self.state.last_action = "day_melt_skip"
            log.warning("DAY MELT skip entries %s", day_melt_reason)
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
        pending: list[tuple[str, float, float, str]] = []

        def _pending_from_pick_jobs(
            *, global_free: int
        ) -> tuple[list[tuple[str, float, float, str]], int]:
            """Build (inst,px,ret,side) from pick_jobs — same side as BT day_flow."""
            out: list[tuple[str, float, float, str]] = []
            free_left = int(global_free)
            shared = bool(getattr(self, "_shared_entry_picks", False))
            jobs_iter = pick_jobs
            if bj01_early:
                # BT: n_cap = wave_n − 已持仓. 0 点占满 3 笔后 1 点不再开.
                # 共享名单仍是满波 3 只；每个号只拿前面这 n_cap 只，不再往下补.
                n_held_all = len(self.state.open_legs or [])
                wave_n = max(1, int(getattr(self.cfg, "bj01_wave_n", 3) or 3))
                new_per = max(0, int(getattr(self.cfg, "bj01_new_per_wave", 0) or 0))
                room = max(0, int(self.cfg.max_slots or 6) - n_held_all)
                if new_per > 0:
                    n_new = min(new_per, room)
                else:
                    n_new = max(0, min(wave_n - n_held_all, room))
                if n_new <= 0:
                    log.info(
                        "bj01 wave full held=%s wave_n=%s — no new entries",
                        n_held_all,
                        wave_n,
                    )
                    return [], 0
                free_left = min(free_left, n_new)
                if shared:
                    left = n_new
                    trimmed: list[tuple[str, int, list]] = []
                    for side, side_cap, side_picks in pick_jobs:
                        take = list(side_picks or [])[:left]
                        left -= len(take)
                        if take:
                            trimmed.append((side, side_cap, take))
                        if left <= 0:
                            break
                    jobs_iter = trimmed
            for side, side_cap, side_picks in jobs_iter:
                side_held_n = sum(
                    1 for x in self.state.open_legs if self._leg_side(x) == side
                )
                if shared:
                    free = min(free_left, len(side_picks))
                else:
                    free = min(free_left, max(0, int(side_cap) - side_held_n))
                if free <= 0:
                    continue
                held_side = {
                    str(x.get("inst_id"))
                    for x in self.state.open_legs
                    if self._leg_side(x) == side
                }
                cand_all = [
                    (i, p, r) for i, p, r in side_picks if i not in held_side
                ]
                if not shared:
                    max_rank = int(getattr(self.cfg, "max_board_pick_rank", 0) or 0)
                    if max_rank > 0:
                        cand_all = cand_all[:max_rank]
                    # 规定（D/bj01）：_bj01_build_pick_jobs 已跳头，此处再跳一次 = 故意双跳头。
                    head_n = int(getattr(self.cfg, "skip_board_head", 0) or 0)
                    if head_n > 0:
                        cand_all = cand_all[head_n:]
                cand: list = []
                filt_side = self._bj01_filter_side(str(side))
                for i, p, r in cand_all:
                    if self._inst_entry_blocked(str(i)):
                        continue
                    # Shared plan already dropped lagging names when the ticker landed.
                    # invert: blag still uses D side so coin set matches D.
                    if not shared and self._entry_btc_lag_skip(str(i), filt_side):
                        continue
                    cand.append((i, p, r))
                    if len(cand) >= min(free, top_n):
                        break
                for i, p, r in cand:
                    out.append((i, p, r, side))
                free_left -= len(cand)
            return out, free_left

        if bool(self.cfg.trend_dir_enabled):
            global_free = max(0, max_slots - len(self.state.open_legs))
            pending, slots_left = _pending_from_pick_jobs(global_free=global_free)
        elif anytime:
            # Must honor pick_jobs side (hedge long → long). Never hardcode short.
            free_slots = max(0, max_slots - len(self.state.open_legs))
            if pick_jobs:
                pending, _left_after = _pending_from_pick_jobs(global_free=free_slots)
                # Cap new opens at top_n unless walk-down already expanded for refill
                if not bj01_early:
                    if len(picks) <= top_n:
                        pending = pending[: min(free_slots, top_n)]
                    else:
                        pending = pending[:free_slots]
                # 本波名额用完时按占满记，避免日志写成还有空位却没开.
                slots_left = 0 if (bj01_early and not pending) else free_slots
            else:
                unheld = [
                    (i, p, r, "short") for i, p, r in picks if i not in held_all
                ]
                cap = free_slots if len(picks) > top_n else min(free_slots, top_n)
                pending = unheld[:cap]
                slots_left = free_slots
        else:
            already = already_sess
            slots_left = max(0, top_n - len(already))
            if pick_jobs:
                pending, _ = _pending_from_pick_jobs(
                    global_free=max(0, max_slots - len(self.state.open_legs))
                )
                pending = [
                    x for x in pending if x[0] not in already
                ][:slots_left]
            else:
                pending = [
                    (i, p, r, "short") for i, p, r in picks if i not in already
                ][:slots_left]

        pending = self._structure_pending(pending)

        if not pending and (already_sess if not anytime else held_all):
            # Nothing new to open this hour
            if anytime and slots_left <= 0:
                self._mark_session_done(session)
            elif already_sess:
                self._mark_session_done(session)
            if anytime and slots_left > 0:
                top_ids = [i for i, _, _ in picks[:top_n]]
                log.info(
                    "refill miss free=%s pending=0 top=%s held=%s picks_n=%s",
                    slots_left,
                    top_ids,
                    sorted(held_all),
                    len(picks),
                )
            self.state.last_action = "hold"
            out.update(
                {
                    "action": "hold",
                    "reason": (
                        f"slots_full={max_slots}"
                        if anytime and slots_left <= 0
                        else (
                            f"refill_no_candidate free={slots_left}"
                            if anytime
                            else f"session_partial_complete={session}"
                        )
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
        # BT-aligned sizing: equity = totalEq (≈ mtm); free = eq − locked margins.
        # bj01: wave=free×0.95; side_budget=wave×(side_plan/n_plan);
        #       each = min(side_budget, free×0.90) / n_survivors_on_side
        # anytime: slot = eq*0.95/N; each = min(slot, free*0.90/n)
        # Do NOT re-shrink by availEq/remaining mid-wave (that under-sizes vs BT).
        bj01_wave = bool(bj01_early)
        locked = self._locked_margin()
        sleeve_eq = self._risk_sleeve_equity(float(eq))
        free_eq = self._bt_free_equity(eq)
        avail_snap = avail if (not self.cfg.dry_run and avail >= 0) else None
        margin_by_inst: dict[str, float] = {}
        if bj01_wave:
            margin_by_inst = self._bj01_margins_for_pending(
                pending,
                pick_jobs,
                eq,
                avail=avail_snap,
            )
            margin_each = (
                sum(margin_by_inst.values()) / float(len(margin_by_inst))
                if margin_by_inst
                else 0.0
            )
        else:
            margin_each = self._margin_budget(
                eq,
                avail=avail_snap,
                now=now,
                n_pending=max(1, n_pending),
                bj01_wave=False,
            )
        n_pick_size = 1 if anytime or bj01_wave else top_n
        if not anytime and not bj01_wave:
            # Legacy non-anytime: window budget was per-window; already per-leg above.
            pass
        n_plan_log = sum(len(sp or []) for _s, _c, sp in (pick_jobs or []))
        self.release_shared_fire()
        log.info(
            "size plan session=%s anytime=%s bj01=%s eq=%.2f sleeve=%.2f "
            "free=%.2f locked=%.2f avail=%.2f slots=%s/%s win_day=%s win_left=%s "
            "margin/leg≈%.2f n_plan=%s pending=%s held=%s margins=%s",
            session,
            anytime,
            bj01_wave,
            eq,
            sleeve_eq,
            free_eq,
            locked,
            avail,
            len(self.state.open_legs),
            max_slots,
            n_win_day,
            n_win_left,
            margin_each,
            n_plan_log,
            n_pending,
            sorted(held_all),
            (
                {k: round(v, 2) for k, v in margin_by_inst.items()}
                if margin_by_inst
                else round(float(margin_each), 2)
            ),
        )
        for i, (inst, last, rr, side) in enumerate(pending):
            try:
                if prep is not None:
                    avail_now = avail
                else:
                    avail_now = self._avail_usdt() if not self.cfg.dry_run else avail
                if not self.cfg.dry_run and avail_now < 0:
                    log.warning("skip %s: availEq lookup failed", inst)
                    continue
                if bj01_wave and margin_by_inst:
                    margin = float(margin_by_inst.get(str(inst), 0.0))
                else:
                    margin = float(margin_each)
                # Hard floor only: if exchange cannot fund this one leg, skip (no re-split).
                if (
                    not self.cfg.dry_run
                    and avail_now >= 0
                    and margin > max(avail_now, 0.0) * 0.90 + 1e-9
                ):
                    log.warning(
                        "skip %s: availEq too low for BT margin %.2f avail=%.2f",
                        inst,
                        margin,
                        avail_now,
                    )
                    continue
                if margin < 1.0:
                    log.warning(
                        "skip %s: BT margin too low margin=%.2f free=%.2f",
                        inst,
                        margin,
                        free_eq,
                    )
                    continue
                sz = self._size(
                    inst,
                    last,
                    n_pick_size,
                    equity=eq,
                    margin_usdt=margin,
                    avail=avail_now if not self.cfg.dry_run else None,
                )
            except Exception as e:
                log.error("size %s: %s", inst, e)
                continue
            if sz <= 0:
                continue
            if side == "long":
                leg = self._place_long(inst, last, sz, session)
            else:
                leg = self._place_short(inst, last, sz, session)
            if leg:
                d = asdict(leg)
                # Persist booked margin so next free = eq − locked matches BT.
                try:
                    d["margin"] = float(margin)
                except Exception:
                    pass
                self._prime_trail_1m_cursor(d)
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
            "lever=%s sl=%s%% tp=%s%% margin=%s dry=%s cool=%s@%.0f%% sl_inst_cool=%ss "
            "consec_sl=%s@%d flat=%s freeze_hour=%s rank_1h=%s trail_arm=%s%% trail_fast=%ss "
            "tp_limit_stagger=%sticks(step%s)@slot%s tp_split=%d band=卤%.2f%%",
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
            (
                f"{int(self.cfg.consec_sl_cool_sec)}s"
                if self.cfg.consec_sl_enabled
                else "off"
            ),
            int(self.cfg.consec_sl_cap or 0) if self.cfg.consec_sl_enabled else 0,
            bool(self.cfg.consec_sl_flat),
            bool(self.cfg.board_freeze_hour),
            bool(getattr(self.cfg, "board_rank_1h", False)),
            float(getattr(self.cfg, "trail_arm", 0) or 0) * 100,
            float(getattr(self.cfg, "trail_fast_sec", 0) or 0),
            int(getattr(self.cfg, "tp_limit_stagger_ticks", 0) or 0),
            self._tp_limit_account_step_ticks(),
            self._tp_limit_stagger_slot_resolved()
            if int(getattr(self.cfg, "tp_limit_stagger_ticks", 0) or 0) > 0
            else "-",
            int(getattr(self.cfg, "tp_limit_split_n", 1) or 1),
            float(getattr(self.cfg, "tp_limit_band_pct", 0.0) or 0) * 100.0,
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
            poll = max(5.0, float(self.cfg.poll_sec or 30.0))
            self._trail_fast_loop_until(time.time() + poll, stop_flag=stop_flag)
