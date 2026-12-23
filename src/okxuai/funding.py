#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKX SWAP funding-rate history: fetch, store, query."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import requests

from .paths import app_root

log = logging.getLogger("okxuai.funding")

# Prefer mirror when www.okx.com SSL is broken on this host
DEFAULT_BASE = "https://www.okx.cab"


def okx_base_url() -> str:
    return (os.getenv("OKX_BASE_URL") or DEFAULT_BASE).rstrip("/")


def funding_dir() -> Path:
    p = app_root() / "data" / "funding"
    p.mkdir(parents=True, exist_ok=True)
    return p


def funding_path(inst_id: str) -> Path:
    safe = inst_id.replace("-", "_").replace("/", "_")
    return funding_dir() / f"{safe}_funding.json"


def load_stored_funding(inst_id: str) -> list[dict[str, Any]]:
    path = funding_path(inst_id)
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(rows, list):
            return rows
    except Exception as e:
        log.warning("load funding %s: %s", inst_id, e)
    return []


def save_stored_funding(inst_id: str, rows: list[dict[str, Any]]) -> None:
    # dedupe by fundingTime
    by_t: dict[int, dict[str, Any]] = {}
    for r in rows:
        try:
            t = int(r.get("fundingTime") or 0)
        except Exception:
            continue
        if t <= 0:
            continue
        by_t[t] = {
            "fundingTime": t,
            "fundingRate": float(r.get("fundingRate") or r.get("realizedRate") or 0),
            "instId": str(r.get("instId") or inst_id),
        }
    ordered = [by_t[k] for k in sorted(by_t)]
    funding_path(inst_id).write_text(json.dumps(ordered, ensure_ascii=False), encoding="utf-8")


def fetch_funding_history_page(
    inst_id: str,
    *,
    after: int | None = None,
    before: int | None = None,
    limit: int = 100,
    timeout: float = 30.0,
) -> list[dict[str, Any]]:
    url = f"{okx_base_url()}/api/v5/public/funding-rate-history"
    params: dict[str, Any] = {"instId": inst_id, "limit": str(min(100, max(1, limit)))}
    if after is not None:
        params["after"] = str(after)
    if before is not None:
        params["before"] = str(before)
    last_err: Exception | None = None
    for attempt in range(5):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            j = r.json()
            if str(j.get("code")) != "0":
                raise RuntimeError(j)
            return list(j.get("data") or [])
        except Exception as e:
            last_err = e
            time.sleep(min(1.5 * (attempt + 1), 8))
    raise RuntimeError(f"funding history fetch failed: {last_err}")


def extend_stored_funding(
    inst_id: str,
    *,
    target_days: float = 400.0,
    pause: float = 0.08,
) -> list[dict[str, Any]]:
    """Backfill funding history until ~target_days (or API empty)."""
    now_ms = int(time.time() * 1000)
    target_after = now_ms - int(target_days * 86_400_000)
    stored = load_stored_funding(inst_id)

    # seed / tip
    try:
        tip = fetch_funding_history_page(inst_id, limit=100)
        stored_dicts = [
            {
                "fundingTime": int(x.get("fundingTime") or 0),
                "fundingRate": float(x.get("fundingRate") or x.get("realizedRate") or 0),
                "instId": inst_id,
            }
            for x in tip
        ]
        # merge
        by_t = {int(r["fundingTime"]): r for r in stored if int(r.get("fundingTime") or 0) > 0}
        for r in stored_dicts:
            if r["fundingTime"] > 0:
                by_t[r["fundingTime"]] = r
        stored = [by_t[k] for k in sorted(by_t)]
        save_stored_funding(inst_id, stored)
    except Exception as e:
        log.warning("funding tip %s: %s", inst_id, e)

    if not stored:
        return []

    oldest = int(stored[0]["fundingTime"])
    stall = 0
    while oldest > target_after:
        try:
            chunk = fetch_funding_history_page(inst_id, after=oldest, limit=100)
            stall = 0
        except Exception as e:
            stall += 1
            log.warning("funding backfill %s: %s", inst_id, e)
            time.sleep(min(2 * stall, 12))
            if stall >= 5:
                break
            continue
        if not chunk:
            break
        before_n = len(stored)
        by_t = {int(r["fundingTime"]): r for r in stored}
        for x in chunk:
            t = int(x.get("fundingTime") or 0)
            if t <= 0:
                continue
            by_t[t] = {
                "fundingTime": t,
                "fundingRate": float(x.get("fundingRate") or x.get("realizedRate") or 0),
                "instId": inst_id,
            }
        stored = [by_t[k] for k in sorted(by_t)]
        new_oldest = int(stored[0]["fundingTime"])
        if new_oldest >= oldest:
            break
        oldest = new_oldest
        if len(stored) == before_n:
            break
        save_stored_funding(inst_id, stored)
        time.sleep(pause)
        if len(chunk) < 50:
            break

    save_stored_funding(inst_id, stored)
    return stored


def funding_index(rows: list[dict[str, Any]]) -> list[tuple[int, float]]:
    """Sorted (fundingTime_ms, rate)."""
    out: list[tuple[int, float]] = []
    for r in rows:
        try:
            out.append((int(r["fundingTime"]), float(r["fundingRate"])))
        except Exception:
            continue
    out.sort()
    return out


def sum_funding_rates(index: list[tuple[int, float]], entry_ms: int, exit_ms: int) -> float:
    """Sum fundingRate for settlements with entry < fundingTime <= exit.

    OKX: positive rate => longs pay shorts. Short PnL += notional * rate.
    """
    if not index or exit_ms <= entry_ms:
        return 0.0
    total = 0.0
    for t, rate in index:
        if t <= entry_ms:
            continue
        if t > exit_ms:
            break
        total += rate
    return total


def estimate_exit_ms(
    *,
    entry_ms: int,
    o: float,
    h: float,
    l: float,
    c: float,
    side: str,
    sl: float,
    hold_ms: int = 24 * 3600 * 1000,
) -> tuple[int, str]:
    """Approximate exit time from path OHLC (no intra-hour). SL => mid-hold."""
    end = entry_ms + hold_ms
    if side == "sell":
        if sl is not None and o > 0 and h >= o * (1 + sl):
            # unknown exact hour; assume hit within first half of path on average
            return entry_ms + hold_ms // 3, "sl"
        return end, "eod"
    if sl is not None and o > 0 and l <= o * (1 - sl):
        return entry_ms + hold_ms // 3, "sl"
    return end, "eod"
