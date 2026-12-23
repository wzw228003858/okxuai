"""Fetch and persist OKX candles — load disk, only fill gaps / refresh tip."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

import requests

from .paths import app_root

log = logging.getLogger("okxuai.history")

BAR_MS: dict[str, int] = {
    "1s": 1_000,
    "5s": 5_000,
    "15s": 15_000,
    "30s": 30_000,
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1H": 3_600_000,
    "1h": 3_600_000,
    "2H": 7_200_000,
    "4H": 14_400_000,
    "6H": 21_600_000,
    "12H": 43_200_000,
    "1D": 86_400_000,
    "1d": 86_400_000,
    "1W": 604_800_000,
}


def panel_min_1h_bars() -> int:
    """Shared live↔BT floor for 1H panel / open-Nh board membership.

    Enough for open(H)/open(H−Nh) with rank_h≤6. Override: ``BT_MIN_BARS`` or
    ``OKXUAI_PANEL_MIN_1H_BARS``. Do **not** use a separate live tip path that
    skips this — that caused freeze_parity CT/QUANT drift vs BT maps.
    """
    raw = (
        os.getenv("BT_MIN_BARS")
        or os.getenv("OKXUAI_PANEL_MIN_1H_BARS")
        or "8"
    ).strip()
    try:
        n = int(float(raw))
    except Exception:
        n = 8
    return max(1, n)


def okx_base_url() -> str:
    return (os.getenv("OKX_BASE_URL") or "https://www.okx.com").rstrip("/")


def data_dir() -> Path:
    return app_root() / "data"


# Back-compat alias (resolved at import; prefer data_dir() in new code)
DATA_DIR = data_dir()


def candles_dir() -> Path:
    p = data_dir() / "candles"
    p.mkdir(parents=True, exist_ok=True)
    return p


def candle_store_path(inst_id: str, bar: str) -> Path:
    safe = inst_id.replace("-", "_").replace("/", "_")
    return candles_dir() / f"{safe}_{bar}.json"


def bar_ms(bar: str) -> int:
    return int(BAR_MS.get(bar, 3_600_000))


def merge_by_ts(*batches: list[list[str]]) -> list[list[str]]:
    by_ts: dict[int, list[str]] = {}
    for batch in batches:
        for r in batch or []:
            try:
                by_ts[int(float(r[0]))] = list(r)
            except Exception:
                continue
    return [by_ts[k] for k in sorted(by_ts)]


def load_stored_candles(inst_id: str, bar: str) -> list[list[str]]:
    path = candle_store_path(inst_id, bar)
    if path.exists():
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(rows, list) and rows:
                return merge_by_ts(rows)
        except Exception as e:
            log.warning("load store %s: %s", path, e)
    # migrate legacy month-tagged dumps if present
    legacy = _load_legacy(inst_id, bar)
    if legacy:
        save_stored_candles(inst_id, bar, legacy)
        return legacy
    return []


def save_stored_candles(inst_id: str, bar: str, rows: list[list[str]]) -> Path:
    """Merge ``rows`` into on-disk store under a file lock (HTTP 拉到的必须落盘)."""
    path = candle_store_path(inst_id, bar)
    rows = merge_by_ts(rows)
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        # Re-read under lock so parallel workers don't clobber each other's bars.
        disk: list[list[str]] = []
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list) and raw:
                    disk = raw
            except Exception:
                disk = []
        rows = merge_by_ts(disk, rows)
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        meta = {
            "instId": inst_id,
            "bar": bar,
            "n": len(rows),
            "start": rows[0][0] if rows else None,
            "end": rows[-1][0] if rows else None,
            "updated_at": time.time(),
            "path": str(path),
        }
        path.with_name(path.stem + "_meta.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    finally:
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
        fh.close()
    return path


def _load_legacy(inst_id: str, bar: str) -> list[list[str]]:
    """Pick the largest legacy `{inst}_{bar}_{months}m.json` if any."""
    safe = inst_id.replace("-", "_")
    ddir = data_dir()
    if not ddir.exists():
        return []
    best: list[list[str]] = []
    for p in ddir.glob(f"{safe}_{bar}_*m.json"):
        if p.name.endswith("_meta.json"):
            continue
        try:
            rows = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(rows, list) and len(rows) > len(best):
                best = rows
        except Exception:
            continue
    return merge_by_ts(best) if best else []


def _session(*, trust_env: bool = False, pool: int = 8) -> requests.Session:
    s = requests.Session()
    # Default False: broken Windows proxies often hang OKX chart tip polls.
    # Callers that need system proxy can pass trust_env=True.
    s.trust_env = trust_env
    # Clash fake-ip: system DNS for www.okx.com often fails in Python; honor
    # explicit proxy even when trust_env=False (set OKX_HTTP_PROXY / HTTPS_PROXY).
    proxy = (
        os.getenv("OKX_HTTP_PROXY")
        or os.getenv("HTTPS_PROXY")
        or os.getenv("HTTP_PROXY")
        or os.getenv("ALL_PROXY")
        or ""
    ).strip()
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    try:
        from requests.adapters import HTTPAdapter

        n = max(4, int(pool))
        adapter = HTTPAdapter(pool_connections=n, pool_maxsize=n)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
    except Exception:
        pass
    return s


def fetch_tip_candles(
    inst_id: str,
    bar: str = "1H",
    *,
    limit: int = 300,
    max_retries: int = 8,
    timeout: float = 30.0,
) -> list[list[str]]:
    """Latest candles via /market/candles (newest first from API → oldest→newest out)."""
    url = f"{okx_base_url()}/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar, "limit": str(min(300, max(1, limit)))}
    last_err: Exception | None = None
    # Chart-sized tips: fewer retries / shorter timeout so UI never stalls.
    light = limit <= 20
    retries = min(max_retries, 3) if light else max_retries
    to = min(timeout, 8.0) if light else timeout
    for attempt in range(retries):
        # Prefer direct; one retry wave may honor proxy env if direct fails.
        for trust in (False, True):
            try:
                session = _session(trust_env=trust)
                resp = session.get(url, params=params, timeout=to)
                resp.raise_for_status()
                payload = resp.json()
                if str(payload.get("code")) != "0":
                    raise RuntimeError(payload)
                raw = payload.get("data") or []
                return list(reversed(raw))
            except Exception as e:
                last_err = e
        time.sleep(min(0.35 * (attempt + 1), 2.0 if light else 12))
    raise RuntimeError(f"tip fetch failed: {last_err}")


def fetch_history_candles(
    inst_id: str,
    bar: str = "1H",
    *,
    after_ms: int | None = None,
    before_ms: int | None = None,
    limit: int = 100,
    pause: float = 0.08,
    max_retries: int = 10,
    max_pages: int | None = None,
    session: Optional[requests.Session] = None,
    timeout: float = 45.0,
) -> list[list[str]]:
    """
    Paginate /api/v5/market/history-candles walking backward in time.
    OKX: `after` = return records earlier than ts.
    `before_ms`: start walking from this ts (exclusive) toward older — use to
    backfill without re-downloading already-stored recent bars.
    Returns candles oldest → newest.
    """
    url = f"{okx_base_url()}/api/v5/market/history-candles"
    sess = session or _session()
    out: list[list[str]] = []
    # First page: if before_ms set, ask for bars older than that point.
    cursor_after: int | None = int(before_ms) if before_ms is not None else None
    pages = 0
    page_limit = min(300, max(1, int(limit)))
    while True:
        if max_pages is not None and pages >= max_pages:
            break
        params: dict[str, Any] = {
            "instId": inst_id,
            "bar": bar,
            "limit": str(page_limit),
        }
        if cursor_after is not None:
            params["after"] = str(cursor_after)
        batch = None
        last_err: Exception | None = None
        for attempt in range(max_retries):
            # Direct first; on DNS/connect failure honor system/OKX proxy (Clash).
            for trust in (False, True):
                try:
                    sess_try = session if (session is not None and not trust) else _session(
                        trust_env=trust
                    )
                    resp = sess_try.get(url, params=params, timeout=timeout)
                    resp.raise_for_status()
                    payload = resp.json()
                    code = str(payload.get("code"))
                    if code == "50011":
                        time.sleep(min(0.4 * (attempt + 1), 8.0))
                        batch = None
                        last_err = RuntimeError(payload)
                        break  # rate-limit: don't flip trust, outer retry
                    if code != "0":
                        raise RuntimeError(payload)
                    batch = payload.get("data") or []
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    msg = str(e).lower()
                    # DNS / connect → try proxy path once
                    if trust is False and (
                        "getaddrinfo" in msg
                        or "name resolution" in msg
                        or "failed to resolve" in msg
                        or "connection" in msg
                    ):
                        continue
                    time.sleep(min(2**attempt * 0.5, 20))
                    break
            if batch is not None:
                break
            if last_err is not None and "50011" not in str(last_err):
                time.sleep(min(2**attempt * 0.5, 20))
        if batch is None:
            raise RuntimeError(f"fetch failed after retries: {last_err}")
        if not batch:
            break
        out.extend(batch)
        pages += 1
        if pages % 50 == 0:
            log.info("history pages=%s candles≈%s oldest_ms=%s", pages, len(out), batch[-1][0])
        oldest_ts = int(batch[-1][0])
        if after_ms is not None and oldest_ts <= after_ms:
            break
        if len(batch) < page_limit:
            break
        cursor_after = oldest_ts
        if pause > 0:
            time.sleep(pause)

    rows = merge_by_ts(out)
    if after_ms is not None:
        rows = [r for r in rows if int(r[0]) >= after_ms]
    if before_ms is not None:
        rows = [r for r in rows if int(r[0]) < int(before_ms)]
    return rows


def extend_stored_candles(
    inst_id: str,
    bar: str = "1m",
    *,
    target_days: float = 365.0,
    pause: float = 0.08,
    save_every_pages: int = 40,
) -> list[list[str]]:
    """
    Grow local candle store backward until ~target_days (or API has no more).
    Efficient: only fetches bars older than current store head.
    """
    ms = bar_ms(bar)
    need = max(100, int(target_days * 24 * 3600 * 1000 / ms))
    stored = load_stored_candles(inst_id, bar)
    now_ms = int(time.time() * 1000)
    target_after = now_ms - int(target_days * 24 * 3600 * 1000)

    if not stored:
        log.info("extend seed empty store %s %s days=%.0f", inst_id, bar, target_days)
        stored = fetch_history_candles(inst_id, bar, after_ms=target_after, pause=pause)
        tip = fetch_tip_candles(inst_id, bar, limit=300)
        stored = merge_by_ts(stored, tip)
        if stored:
            save_stored_candles(inst_id, bar, stored)
        return stored

    if len(stored) >= need and int(stored[0][0]) <= target_after + ms:
        # already long enough — still tip/gap refresh
        return ensure_candles(inst_id, bar, limit=need, refresh_tip=True)

    oldest = int(stored[0][0])
    if oldest <= target_after + ms:
        log.info(
            "extend %s %s already covers target (oldest=%s need_after=%s n=%d)",
            inst_id,
            bar,
            oldest,
            target_after,
            len(stored),
        )
        return ensure_candles(inst_id, bar, limit=need, refresh_tip=True)

    log.info(
        "extend %s %s n=%d days≈%.1f → target_days=%.0f (backfill older than %s)",
        inst_id,
        bar,
        len(stored),
        len(stored) * ms / 86_400_000,
        target_days,
        oldest,
    )
    # Walk older in chunks; persist periodically so long 1m runs are resumable.
    cursor = oldest
    added = 0
    stall = 0
    while cursor > target_after + ms and len(stored) < need * 1.02:
        try:
            chunk = fetch_history_candles(
                inst_id,
                bar,
                after_ms=target_after,
                before_ms=cursor,
                pause=pause,
                max_pages=save_every_pages,
            )
        except Exception as e:
            stall += 1
            log.warning("extend fetch error (%d): %s — backoff", stall, e)
            time.sleep(min(5 * stall, 60))
            if stall >= 8:
                log.error("extend abort after repeated network failures; progress saved")
                break
            continue
        stall = 0
        if not chunk:
            log.info("extend stop: no more history before %s", cursor)
            break
        before_n = len(stored)
        stored = merge_by_ts(chunk, stored)
        added += len(stored) - before_n
        new_oldest = int(stored[0][0])
        if new_oldest >= cursor:
            log.info("extend stop: cursor did not move (%s)", cursor)
            break
        cursor = new_oldest
        save_stored_candles(inst_id, bar, stored)
        log.info(
            "extend progress %s %s n=%d days≈%.1f oldest=%s +%d",
            inst_id,
            bar,
            len(stored),
            len(stored) * ms / 86_400_000,
            cursor,
            added,
        )
        if len(chunk) < 50:
            break

    # tip / forward gap
    try:
        tip = fetch_tip_candles(inst_id, bar, limit=300)
        stored = merge_by_ts(stored, tip)
    except Exception as e:
        log.warning("extend tip failed: %s", e)
    if now_ms - int(stored[-1][0]) > int(ms * 1.5):
        try:
            gap = fetch_candles_after(inst_id, bar, after_ts_ms=int(stored[-1][0]))
            stored = merge_by_ts(stored, gap)
        except Exception as e:
            log.warning("extend gap-fill failed: %s", e)
    save_stored_candles(inst_id, bar, stored)
    log.info(
        "extend done %s %s n=%d days≈%.1f",
        inst_id,
        bar,
        len(stored),
        len(stored) * ms / 86_400_000,
    )
    return stored


def fetch_candles_after(
    inst_id: str,
    bar: str,
    *,
    after_ts_ms: int,
    limit: int = 100,
    pause: float = 0.08,
    max_pages: int = 40,
) -> list[list[str]]:
    """
    Fill forward gap: OKX `before` = records newer than ts.
    Walks forward from after_ts_ms toward now.
    """
    url = f"{okx_base_url()}/api/v5/market/history-candles"
    session = _session()
    out: list[list[str]] = []
    cursor_before = int(after_ts_ms)
    pages = 0
    while pages < max_pages:
        params: dict[str, Any] = {
            "instId": inst_id,
            "bar": bar,
            "limit": str(limit),
            "before": str(cursor_before),
        }
        batch = None
        for attempt in range(5):
            try:
                resp = session.get(url, params=params, timeout=45)
                resp.raise_for_status()
                payload = resp.json()
                if str(payload.get("code")) != "0":
                    raise RuntimeError(payload)
                batch = payload.get("data") or []
                break
            except Exception:
                time.sleep(min(2**attempt * 0.3, 6))
        if not batch:
            break
        # API returns newest→oldest within page
        batch_asc = list(reversed(batch))
        # keep only strictly newer than after_ts
        batch_asc = [r for r in batch_asc if int(r[0]) > int(after_ts_ms)]
        if not batch_asc:
            break
        out.extend(batch_asc)
        newest = int(batch_asc[-1][0])
        if newest <= cursor_before:
            break
        cursor_before = newest
        pages += 1
        if len(batch) < limit:
            break
        time.sleep(pause)
    return merge_by_ts(out)


def ensure_candles(
    inst_id: str,
    bar: str = "1H",
    *,
    limit: int = 300,
    min_bars: Optional[int] = None,
    seed_months: float = 14.0,
    tip_limit: int = 100,
    refresh_tip: bool = True,
) -> list[list[str]]:
    """
    Load local store; only network for:
      1) empty store → seed history
      2) gap after last stored bar → forward fill
      3) tip refresh (latest ~tip_limit bars, updates forming candle)

    refresh_tip=False: disk/gap only (fast chart path when memory cache is warm enough).

    Returns oldest→newest, truncated to `limit` from the end.
    """
    need = max(int(limit), int(min_bars or 0), 40)
    stored = load_stored_candles(inst_id, bar)
    ms = bar_ms(bar)
    fetched_extra: list[list[str]] = []
    tip: list[list[str]] = []

    if not stored:
        now_ms = int(time.time() * 1000)
        after_ms = now_ms - int(seed_months * 30 * 24 * 3600 * 1000)
        log.info("candle seed %s %s months=%.1f", inst_id, bar, seed_months)
        try:
            stored = fetch_history_candles(inst_id, bar, after_ms=after_ms)
        except Exception as e:
            log.warning("seed history failed: %s — tip only", e)
            stored = []
        try:
            tip = fetch_tip_candles(inst_id, bar, limit=min(300, max(tip_limit, 100)))
        except Exception as e:
            log.warning("seed tip failed: %s", e)
        stored = merge_by_ts(stored, tip)
        if stored:
            save_stored_candles(inst_id, bar, stored)
        return stored[-need:] if len(stored) > need else stored

    last_ts = int(stored[-1][0])
    now_ms = int(time.time() * 1000)
    # gap larger than ~1.5 bars → forward-fill missing closed bars
    if now_ms - last_ts > int(ms * 1.5):
        try:
            gap = fetch_candles_after(inst_id, bar, after_ts_ms=last_ts)
            if gap:
                log.info(
                    "candle gap-fill %s %s +%d (from %s)",
                    inst_id,
                    bar,
                    len(gap),
                    last_ts,
                )
                fetched_extra = gap
        except Exception as e:
            log.warning("gap-fill failed: %s", e)

    if refresh_tip:
        try:
            tip = fetch_tip_candles(inst_id, bar, limit=min(300, max(tip_limit, 30)))
        except Exception as e:
            log.warning("tip refresh failed: %s", e)

    merged = merge_by_ts(stored, fetched_extra, tip)
    # persist when we got new bars or tip updated last few
    if len(merged) != len(stored) or (
        tip and stored and int(tip[-1][0]) >= int(stored[-1][0])
    ):
        # avoid rewriting huge files every poll if nothing changed past last 3
        changed = len(merged) != len(stored)
        if not changed and tip and stored:
            for r in tip[-5:]:
                ts = int(r[0])
                old = next((x for x in stored if int(x[0]) == ts), None)
                if old is None or old[1:5] != r[1:5]:
                    changed = True
                    break
        if changed:
            save_stored_candles(inst_id, bar, merged)

    # if still shorter than need, backfill older history once (from store head only)
    if len(merged) < need:
        oldest = int(merged[0][0]) if merged else now_ms
        after_ms = oldest - (need - len(merged) + 20) * ms
        try:
            older = fetch_history_candles(
                inst_id, bar, after_ms=after_ms, before_ms=oldest
            )
            if older:
                log.info("candle backfill older %s %s +%d", inst_id, bar, len(older))
                merged = merge_by_ts(older, merged)
                save_stored_candles(inst_id, bar, merged)
        except Exception as e:
            log.warning("older backfill failed: %s", e)

    return merged[-need:] if len(merged) > need else merged


def load_or_fetch(
    inst_id: str = "XAU-USDT-SWAP",
    bar: str = "1H",
    months: float = 14,
    force: bool = False,
) -> list[list[str]]:
    """Back-compat for scripts: prefer living store; optionally force reseeds."""
    if force:
        path = candle_store_path(inst_id, bar)
        if path.exists():
            path.unlink()
        meta = path.with_name(path.stem + "_meta.json")
        if meta.exists():
            meta.unlink()
    # Prefer extend for long histories (esp. 1m) — resumable & no re-download.
    days = float(months) * 30.0
    return extend_stored_candles(inst_id, bar, target_days=days)


def bj_hour_floor_ms(now_ms: int | None = None) -> int:
    """BJ calendar hour open timestamp (ms)."""
    from datetime import datetime, timedelta, timezone

    bj = timezone(timedelta(hours=8))
    ts = int(now_ms if now_ms is not None else time.time() * 1000)
    dt = datetime.fromtimestamp(ts / 1000.0, tz=bj).replace(minute=0, second=0, microsecond=0)
    return int(dt.timestamp() * 1000)


def recent_1h_closed_coverage(
    rows: list[list[str]],
    *,
    need_bars: int = 24,
    hour_floor_ms: int | None = None,
) -> tuple[int, int, list[int]]:
    """How many of the last ``need_bars`` *closed* 1H bars are present.

    Closed window = [hour_floor - need_bars*1H, hour_floor). Returns
    (present, need_bars, missing_ts_list).
    """
    need = max(1, int(need_bars))
    floor_ms = int(hour_floor_ms if hour_floor_ms is not None else bj_hour_floor_ms())
    ms = bar_ms("1H")
    want = [floor_ms - i * ms for i in range(need, 0, -1)]
    have: set[int] = set()
    for r in rows or []:
        try:
            have.add(int(float(r[0])))
        except Exception:
            continue
    missing = [t for t in want if t not in have]
    return need - len(missing), need, missing


def ensure_recent_1h_bars(
    inst_id: str,
    *,
    need_bars: int = 24,
    hour_floor_ms: int | None = None,
) -> dict[str, Any]:
    """Ensure local 1H store covers the last ``need_bars`` closed hours (+ tip).

    Used by live board startup so open24 / trailing-vol rank does not gap-fill
    mid-freeze. Empty stores seed lightly (~3d), not 14 months.
    """
    need = max(1, int(need_bars))
    floor_ms = int(hour_floor_ms if hour_floor_ms is not None else bj_hour_floor_ms())
    stored = load_stored_candles(inst_id, "1H")
    present, _, missing = recent_1h_closed_coverage(
        stored, need_bars=need, hour_floor_ms=floor_ms
    )
    stale = True
    if stored:
        try:
            stale = int(float(stored[-1][0])) < floor_ms - int(bar_ms("1H") * 1.5)
        except Exception:
            stale = True
    if present >= need and not stale and not missing:
        return {
            "inst": inst_id,
            "ok": True,
            "filled": False,
            "present": present,
            "need": need,
            "n": len(stored),
        }
    # Pull tip + gap; seed short history only if empty.
    seed_m = 0.12 if not stored else 14.0
    try:
        rows = ensure_candles(
            inst_id,
            "1H",
            limit=max(48, need + 12),
            min_bars=need + 2,
            tip_limit=max(36, need + 8),
            refresh_tip=True,
            seed_months=seed_m,
        )
    except Exception as e:
        log.warning("ensure_recent_1h %s failed: %s", inst_id, e)
        return {
            "inst": inst_id,
            "ok": False,
            "filled": True,
            "error": str(e),
            "present": present,
            "need": need,
        }
    present2, _, missing2 = recent_1h_closed_coverage(
        rows, need_bars=need, hour_floor_ms=floor_ms
    )
    return {
        "inst": inst_id,
        "ok": present2 >= need,
        "filled": True,
        "present": present2,
        "need": need,
        "missing_n": len(missing2),
        "n": len(rows),
    }


def ensure_universe_recent_1h(
    inst_ids: list[str],
    *,
    need_bars: int = 24,
    max_workers: int | None = None,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Parallel ensure of last ``need_bars`` closed 1H bars for a universe."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    ids = [str(i) for i in inst_ids if i]
    if not ids:
        return {
            "n": 0,
            "ok_n": 0,
            "filled_n": 0,
            "fail_n": 0,
            "need_bars": int(need_bars),
            "sec": 0.0,
        }
    floor_ms = bj_hour_floor_ms()
    workers = int(max_workers) if max_workers is not None else 6
    workers = max(1, min(32, workers))
    t0 = time.time()
    ok_n = filled_n = fail_n = 0
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {
            ex.submit(
                ensure_recent_1h_bars,
                inst,
                need_bars=need_bars,
                hour_floor_ms=floor_ms,
            ): inst
            for inst in ids
        }
        for fut in as_completed(futs):
            done += 1
            try:
                r = fut.result()
            except Exception as e:
                log.warning("universe 1H ensure worker: %s", e)
                r = {"ok": False}
            if r.get("filled"):
                filled_n += 1
            if r.get("ok"):
                ok_n += 1
            else:
                fail_n += 1
            if on_progress and (done % 25 == 0 or done == len(ids)):
                try:
                    on_progress(done, len(ids), time.time() - t0)
                except Exception:
                    pass
    return {
        "n": len(ids),
        "ok_n": ok_n,
        "filled_n": filled_n,
        "fail_n": fail_n,
        "need_bars": int(need_bars),
        "workers": workers,
        "hour_floor_ms": floor_ms,
        "sec": round(time.time() - t0, 1),
    }


# --- BT / fill: keep local 1H universe = live OKX USDT-SWAP ---

LEV_BASE_MARKERS: tuple[str, ...] = ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")
_BT_UNI_SYNC_DONE: bool = False
_BT_UNI_SYNC_RESULT: dict[str, Any] | None = None


def universe_cache_path() -> Path:
    return app_root() / "runs" / "universe_all_usdt_swap.json"


DAY_MS = 86_400_000


def load_inst_list_times(*, path: Path | None = None) -> dict[str, int]:
    """instId → listTime ms from ``universe_all_usdt_swap.json`` (0 entries skipped)."""
    p = path or universe_cache_path()
    out: dict[str, int] = {}
    if not p.exists():
        return out
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("load listTimes from %s failed: %s", p, e)
        return out
    for it in raw.get("instruments") or []:
        try:
            inst = str(it.get("instId") or "").strip()
            lt = int(it.get("listTime") or 0)
        except Exception:
            continue
        if inst and lt > 0:
            out[inst] = lt
    return out


def inst_too_young(
    inst: str,
    now_ms: int,
    *,
    min_list_age_days: float,
    list_times: dict[str, int],
) -> bool:
    """True if listed < min_list_age_days ago. Unknown listTime → False (allow)."""
    try:
        days = float(min_list_age_days or 0)
    except Exception:
        days = 0.0
    if days <= 0:
        return False
    try:
        lt = int(list_times.get(str(inst)) or 0)
    except Exception:
        lt = 0
    if lt <= 0:
        return False
    return int(now_ms) - lt < int(days * DAY_MS)


def is_leveraged_swap_base(base: str) -> bool:
    b = str(base or "").upper()
    return any(t in b for t in LEV_BASE_MARKERS)


def fetch_usdt_swap_instruments(
    *,
    write_cache: bool = True,
    timeout: float = 60.0,
) -> list[dict[str, Any]]:
    """Live OKX SWAP instruments ending in -USDT-SWAP (excl. leveraged tokens)."""
    r = requests.get(
        f"{okx_base_url()}/api/v5/public/instruments",
        params={"instType": "SWAP"},
        timeout=timeout,
    )
    r.raise_for_status()
    j = r.json()
    if str(j.get("code")) != "0":
        raise RuntimeError(j)
    out: list[dict[str, Any]] = []
    for x in j.get("data") or []:
        inst = str(x.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        if str(x.get("state") or "") != "live":
            continue
        base = inst.split("-")[0]
        if is_leveraged_swap_base(base):
            continue
        out.append(
            {
                "instId": inst,
                "listTime": int(x.get("listTime") or 0),
            }
        )
    out.sort(key=lambda z: z["instId"])
    if write_cache:
        path = universe_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"n": len(out), "instruments": out}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return out


def local_usdt_swap_1h_insts(*, min_bars: int = 1) -> set[str]:
    """InstIds that already have a usable local 1H store."""
    cdir = candles_dir()
    out: set[str] = set()
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2])
        inst = f"{base}-USDT-SWAP"
        if min_bars <= 1:
            out.add(inst)
            continue
        try:
            rows = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(rows, list) and len(rows) >= int(min_bars):
            out.add(inst)
    return out


def _fill_new_swap_1h(inst: str, list_ms: int, *, pause: float = 0.06) -> dict[str, Any]:
    """Download 1H from listTime (or ~30d) for a newly listed / missing coin."""
    now_ms = int(time.time() * 1000)
    if list_ms and list_ms > 0:
        after = max(0, int(list_ms) - 86_400_000)
        days = max(3.0, (now_ms - after) / 86_400_000 + 2.0)
    else:
        days = 30.0
    t0 = time.time()
    try:
        rows = extend_stored_candles(inst, "1H", target_days=days, pause=pause)
        return {
            "inst": inst,
            "ok": bool(rows),
            "n": len(rows or []),
            "sec": round(time.time() - t0, 1),
        }
    except Exception as e:
        return {
            "inst": inst,
            "ok": False,
            "n": 0,
            "err": str(e)[:200],
            "sec": round(time.time() - t0, 1),
        }


def ensure_missing_usdt_swap_1h(
    *,
    min_bars: int = 1,
    max_workers: int | None = None,
    pause: float = 0.06,
    once_per_process: bool = True,
) -> dict[str, Any]:
    """Refresh live instrument list; download 1H for coins with no local store.

    ``min_bars``: treat local file as present if it has at least this many rows
    (default 1 — avoid re-fetch loops while a new listing still has <48h history).
    Panel / open-Nh board membership uses ``panel_min_1h_bars()`` (shared live↔BT).

    Call at BT start so panel can include newly listed swaps.
    Skip with BT_SKIP_UNIVERSE_SYNC=1 / OKXUAI_BT_SKIP_UNIVERSE_SYNC=1.
    """
    global _BT_UNI_SYNC_DONE, _BT_UNI_SYNC_RESULT
    if once_per_process and _BT_UNI_SYNC_DONE and _BT_UNI_SYNC_RESULT is not None:
        return _BT_UNI_SYNC_RESULT

    raw = (
        os.getenv("BT_SKIP_UNIVERSE_SYNC")
        or os.getenv("OKXUAI_BT_SKIP_UNIVERSE_SYNC")
        or ""
    ).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        out = {"skipped": True, "reason": "BT_SKIP_UNIVERSE_SYNC", "new_n": 0}
        if once_per_process:
            _BT_UNI_SYNC_DONE = True
            _BT_UNI_SYNC_RESULT = out
        return out

    t0 = time.time()
    try:
        items = fetch_usdt_swap_instruments(write_cache=True)
    except Exception as e:
        out = {
            "skipped": False,
            "ok": False,
            "error": str(e)[:240],
            "new_n": 0,
            "sec": round(time.time() - t0, 1),
        }
        log.warning("BT universe sync instruments failed: %s", e)
        if once_per_process:
            _BT_UNI_SYNC_DONE = True
            _BT_UNI_SYNC_RESULT = out
        return out

    have = local_usdt_swap_1h_insts(min_bars=max(1, int(min_bars)))
    missing = [it for it in items if it["instId"] not in have]
    workers = int(max_workers) if max_workers is not None else max(
        2, min(8, (os.cpu_count() or 8) - 2)
    )
    workers = max(1, min(16, workers))

    filled: list[dict[str, Any]] = []
    fail_n = 0
    if missing:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        log.info(
            "BT universe sync: exchange=%d local_ok=%d missing=%d workers=%d",
            len(items),
            len(have),
            len(missing),
            workers,
        )
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {
                ex.submit(
                    _fill_new_swap_1h,
                    it["instId"],
                    int(it.get("listTime") or 0),
                    pause=pause,
                ): it["instId"]
                for it in missing
            }
            for fut in as_completed(futs):
                r = fut.result()
                filled.append(r)
                if not r.get("ok"):
                    fail_n += 1
                else:
                    log.info(
                        "BT universe sync filled %s n=%s (%.1fs)",
                        r.get("inst"),
                        r.get("n"),
                        r.get("sec") or 0,
                    )
    else:
        log.info(
            "BT universe sync: exchange=%d local_ok=%d missing=0 (%.1fs)",
            len(items),
            len(have),
            time.time() - t0,
        )

    out = {
        "skipped": False,
        "ok": fail_n == 0,
        "exchange_n": len(items),
        "local_ok_n": len(have),
        "new_n": len(missing),
        "filled_ok_n": sum(1 for r in filled if r.get("ok")),
        "fail_n": fail_n,
        "new_insts": [it["instId"] for it in missing],
        "workers": workers,
        "sec": round(time.time() - t0, 1),
    }
    if once_per_process:
        _BT_UNI_SYNC_DONE = True
        _BT_UNI_SYNC_RESULT = out
    return out
