#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ONE-SHOT: flatten before next BJ hour, record eq0 for BT — do NOT stop live.

- Default: flatten ~40s BEFORE hour open (e.g. 23:59:20), then stamp session
  live_start=that hour (:00).
- Runs once and exits. Does NOT schedule daily midnight flats.
- Marker file prevents accidental re-run for the same target hour.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
SESSION = ROOT / "runs" / "live_session_eq500.json"
MARKER = ROOT / "runs" / "live_eq500_oneshot_flat.done"
LOG = ROOT / "runs" / "bt_flows" / "live_eq500_hourly" / "flat_record.log"


def _log(msg: str) -> None:
    line = f"{datetime.now(BJ):%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _target_hour() -> datetime:
    raw = (os.environ.get("TARGET_HOUR") or "").strip()
    if raw:
        return datetime.strptime(raw, "%Y-%m-%dT%H").replace(tzinfo=BJ)
    now = datetime.now(BJ)
    return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def _client():
    sys.path.insert(0, str(ROOT / "src"))
    from dotenv import dotenv_values
    from okxuai.client import OkxClient

    env: dict[str, str] = {}
    if (ROOT / ".env").exists():
        env.update(
            {k: str(v) for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
        )
    for p in sorted((ROOT / "accounts").glob("*.env")):
        if p.stem.startswith("_") or p.stem == "default":
            continue
        env.update({k: str(v) for k, v in dotenv_values(p).items() if v is not None})
        break
    key = env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or ""
    secret = env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or ""
    phrase = env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ""
    if not (key and secret and phrase):
        raise SystemExit("missing OKX API keys")
    return OkxClient(
        key,
        secret,
        phrase,
        base_url=(env.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=(env.get("OKX_MODE") or "live").strip().lower() == "demo",
    )


def _positions(c) -> list[dict]:
    raw = c.get_positions(inst_type="SWAP") or {}
    data = raw.get("data") if isinstance(raw, dict) else raw
    return [r for r in (data or []) if isinstance(r, dict)]


def _eq_usdt(c) -> float:
    bal_raw = c.get_balance("USDT") or {}
    bal_list = bal_raw.get("data") if isinstance(bal_raw, dict) else None
    bal = (bal_list[0] if isinstance(bal_list, list) and bal_list else bal_raw) or {}
    details = bal.get("details") or []
    if isinstance(details, list):
        for d in details:
            if str(d.get("ccy") or "") == "USDT":
                return float(d.get("eq") or d.get("cashBal") or 0)
    return float(bal.get("totalEq") or bal.get("eq") or 0)


def _flatten(c) -> None:
    for row in _positions(c):
        inst = str(row.get("instId") or "")
        if not inst:
            continue
        try:
            psz = float(row.get("pos") or 0)
        except Exception:
            psz = 0.0
        if abs(psz) < 1e-12:
            continue
        side = str(row.get("posSide") or "").lower()
        mgn = str(row.get("mgnMode") or "cross")
        kwargs: dict = {"mgn_mode": mgn, "auto_cancel": True}
        if side in ("long", "short"):
            kwargs["pos_side"] = side
        _log(f"close {inst} side={side or 'net'} pos={psz}")
        try:
            c.close_position(inst, **kwargs)
        except Exception as e:
            _log(f"close fail {inst}: {e}")
    time.sleep(1.2)
    left = [r for r in _positions(c) if abs(float(r.get("pos") or 0)) > 1e-12]
    _log(f"positions left={len(left)}")


def _clear_local_legs(account: str = "wzwzh") -> None:
    st_path = ROOT / "runs" / "accounts" / account / "live_board_crush_state.json"
    if not st_path.exists():
        return
    try:
        st = json.loads(st_path.read_text(encoding="utf-8"))
        st["open_legs"] = []
        st["close_resolve_pending"] = {}
        st_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        _log("cleared local open_legs on disk")
    except Exception as e:
        _log(f"clear state skip: {e}")


def _write_session(start: datetime, eq0: float) -> None:
    # Optional: comma-separated hour keys to skip in hourly monitor
    # e.g. SKIP_COMPARE_HOURS=2026-09-13T02,2026-09-13T03
    skip_raw = (os.environ.get("SKIP_COMPARE_HOURS") or "").strip()
    skip_hours = [x.strip() for x in skip_raw.split(",") if x.strip()]
    note = (os.environ.get("SESSION_NOTE") or "").strip() or (
        "ONE-SHOT flatten before hour open; record eq0 only. "
        "No daily midnight flat. Live keeps running; BT=1H open24+quote vol."
    )
    reason = (os.environ.get("RESTART_REASON") or "").strip()
    sess = {
        "account": "wzwzh",
        "eq0": round(float(eq0), 6),
        "live_start_bj": start.strftime("%Y-%m-%d %H:%M:%S"),
        "live_start_iso": start.isoformat(),
        "live_start_ms": int(start.timestamp() * 1000),
        "pack": "recommend_F_sl10.json",
        "compare": "prev_closed_hour_only",
        "oneshot_flat": True,
        "oneshot_flat_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "live_kept_running": True,
        "positions_at_start": [],
        "note": note,
    }
    if reason:
        sess["restart_reason"] = reason
    if skip_hours:
        sess["skip_compare_hours"] = skip_hours
    SESSION.write_text(json.dumps(sess, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(f"session start={sess['live_start_bj']} eq0={sess['eq0']}")
    if skip_hours:
        _log(f"skip_compare_hours={skip_hours}")


def main() -> int:
    target = _target_hour()
    target_key = target.strftime("%Y-%m-%dT%H")

    # Already done for this hour → exit (never daily auto-flat).
    if MARKER.exists():
        try:
            done = json.loads(MARKER.read_text(encoding="utf-8"))
            if str(done.get("target_hour") or "") == target_key:
                _log(f"skip: oneshot already done for {target_key}")
                return 0
        except Exception:
            pass

    # Flatten BEFORE hour open (default 40s early → e.g. 23:59:20).
    before = float(os.environ.get("FLAT_BEFORE_SEC") or 40)
    when = target - timedelta(seconds=max(5.0, before))
    if when <= datetime.now(BJ):
        # Too late for "before"; flat immediately but still stamp target :00.
        when = datetime.now(BJ)
        _log(f"WARN past prep window; flat ASAP then stamp {target_key}")

    _log(
        f"ONE-SHOT only: flat at {when.isoformat()} (before {target_key}), "
        f"then exit — no daily repeat"
    )
    while True:
        now = datetime.now(BJ)
        left = (when - now).total_seconds()
        if left <= 0:
            break
        time.sleep(0.2 if left < 5 else min(10.0, left * 0.4))

    _log("=== oneshot flat+record (live not stopped) ===")
    c = _client()
    _flatten(c)
    eq0 = _eq_usdt(c)
    _log(f"eq_after_flat={eq0}")
    _clear_local_legs("wzwzh")
    _write_session(target, eq0)
    MARKER.write_text(
        json.dumps(
            {
                "target_hour": target_key,
                "done_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
                "eq0": eq0,
                "note": "one-shot; do not schedule again",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _log(f"=== oneshot done; marker={MARKER.name}; live continues normally ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
