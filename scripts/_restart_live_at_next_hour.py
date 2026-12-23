#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean parity restart at next BJ hour open.

- Wait until target hour (default: next :00)
- Stop live-board
- Flatten all SWAP shorts/longs
- Record eq0, clear local open_legs, set live_session
- Start live immediately (no BT tip / no blocking 1H rebuild)
- BT candle tip stays in hourly monitor only (after the hour closes)

Does NOT run universe tip here — that belongs to the compare job.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
SESSION = ROOT / "runs" / "live_session_eq500.json"
LOG = ROOT / "runs" / "bt_flows" / "live_eq500_hourly" / "midnight_restart.log"


def _log(msg: str) -> None:
    line = f"{datetime.now(BJ):%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _target_hour(now: datetime | None = None) -> datetime:
    """Next BJ hour open; if HOUR=YYYY-mm-ddTHH set, use that."""
    raw = (os.environ.get("TARGET_HOUR") or "").strip()
    if raw:
        return datetime.strptime(raw, "%Y-%m-%dT%H").replace(tzinfo=BJ)
    now = now or datetime.now(BJ)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return nxt


def _stop_live() -> None:
    try:
        import psutil  # type: ignore

        for p in psutil.process_iter(["pid", "cmdline"]):
            cmd = " ".join(p.info.get("cmdline") or [])
            if "main.py" in cmd and "--live-board" in cmd:
                _log(f"stop live pid={p.pid}")
                p.terminate()
                try:
                    p.wait(timeout=8)
                except Exception:
                    p.kill()
        return
    except Exception:
        pass
    # fallback: powershell
    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
            "Where-Object { $_.CommandLine -match 'live-board' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
        ],
        cwd=str(ROOT),
        check=False,
    )
    time.sleep(2)


def _flatten_via_okx() -> float:
    """Close all SWAP positions; return USDT eq after flat."""
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from dotenv import dotenv_values

    from okxuai.client import OkxClient

    env: dict[str, str] = {}
    root_env = ROOT / ".env"
    if root_env.exists():
        env.update({k: str(v) for k, v in dotenv_values(root_env).items() if v is not None})
    for p in sorted((ROOT / "accounts").glob("*.env")):
        if p.stem.startswith("_") or p.stem == "default":
            continue
        env.update({k: str(v) for k, v in dotenv_values(p).items() if v is not None})
        break

    key = env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or ""
    secret = env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or ""
    phrase = env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ""
    if not (key and secret and phrase):
        raise SystemExit("missing OKX API keys for flatten")
    c = OkxClient(
        key,
        secret,
        phrase,
        base_url=(env.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=(env.get("OKX_MODE") or "live").strip().lower() == "demo",
    )
    raw = c.get_positions(inst_type="SWAP") or {}
    pos = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(pos, list):
        pos = []
    for row in pos:
        if not isinstance(row, dict):
            continue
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
    time.sleep(1.5)
    raw2 = c.get_positions(inst_type="SWAP") or {}
    pos2 = raw2.get("data") if isinstance(raw2, dict) else raw2
    if not isinstance(pos2, list):
        pos2 = []
    left = [r for r in pos2 if abs(float(r.get("pos") or 0)) > 1e-12]
    _log(f"positions left={len(left)}")
    bal_raw = c.get_balance("USDT") or {}
    bal_list = bal_raw.get("data") if isinstance(bal_raw, dict) else None
    bal = (bal_list[0] if isinstance(bal_list, list) and bal_list else bal_raw) or {}
    eq = None
    try:
        details = bal.get("details") or []
        if isinstance(details, list):
            for d in details:
                if str(d.get("ccy") or "") == "USDT":
                    eq = float(d.get("eq") or d.get("cashBal") or 0)
                    break
        if eq is None and bal.get("totalEq") is not None:
            eq = float(bal.get("totalEq"))
    except Exception:
        eq = None
    if eq is None:
        eq = float(bal.get("eq") or bal.get("totalEq") or 0)
    _log(f"eq_after_flat={eq}")
    return float(eq)


def _clear_state(account: str = "wzwzh") -> None:
    st_path = ROOT / "runs" / "accounts" / account / "live_board_crush_state.json"
    if not st_path.exists():
        return
    st = json.loads(st_path.read_text(encoding="utf-8"))
    bak = st_path.with_name(
        f"live_board_crush_state_pre_{datetime.now(BJ):%H%M%S}.json"
    )
    bak.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    st["open_legs"] = []
    st["funding_hedges"] = {}
    st["sl_inst_cool_until"] = {}
    st["close_resolve_pending"] = {}
    st["consec_sl_streak"] = 0
    st["consec_sl_cool_until"] = 0.0
    st_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"state cleared → {st_path}")


def _write_session(start: datetime, eq0: float) -> None:
    sess = {
        "account": "wzwzh",
        "eq0": round(float(eq0), 6),
        "live_start_bj": start.strftime("%Y-%m-%d %H:%M:%S"),
        "live_start_iso": start.isoformat(),
        "live_start_ms": int(start.timestamp() * 1000),
        "pack": "recommend_F_sl10.json",
        "compare": "prev_closed_hour_only",
        "flatten_before_start": True,
        "flatten_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "positions_at_start": [],
        "note": (
            "Clean hour restart: flatten+eq0 only. Live starts at hour open; "
            "BT tip/universe fill only in hourly compare job (never blocks live)."
        ),
    }
    SESSION.write_text(json.dumps(sess, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(f"session start={sess['live_start_bj']} eq0={sess['eq0']}")


def _start_live() -> None:
    # Detach so this waiter can exit; pass through BOARD_ARM_AFTER_HOUR
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
    log_path = ROOT / "runs" / "bt_flows" / "live_eq500_hourly" / "live_board.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path, "a", encoding="utf-8", errors="replace")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    subprocess.Popen(
        [sys.executable, "main.py", "--live-board", "--skip-preflight"],
        cwd=str(ROOT),
        stdout=out,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
        close_fds=True,
        env=env,
    )
    _log(f"live started → log {log_path} ARM_AFTER={env.get('BOARD_ARM_AFTER_HOUR')}")


def main() -> int:
    target = _target_hour()
    # Front-load stop/flatten/session; near :00 only start live.
    prep_ahead = float(os.environ.get("PREP_AHEAD_SEC") or 150)  # ~2.5 min
    start_ahead = float(os.environ.get("START_AHEAD_SEC") or 25)  # start early, arm at hour
    prep_at = target - timedelta(seconds=max(30.0, prep_ahead))
    start_at = target - timedelta(seconds=max(0.0, start_ahead))
    _log(
        f"target={target.isoformat()} prep_at={prep_at:%H:%M:%S} "
        f"start_at={start_at:%H:%M:%S} (no BT tip)"
    )

    def _sleep_until(when: datetime) -> None:
        while True:
            now = datetime.now(BJ)
            left = (when - now).total_seconds()
            if left <= 0:
                return
            time.sleep(0.2 if left < 5 else min(10.0, left * 0.5))

    _sleep_until(prep_at)
    _log("=== PREP begin (stop+flatten+session) ===")
    _stop_live()
    eq0 = _flatten_via_okx()
    _clear_state("wzwzh")
    _write_session(target, eq0)
    _log("=== PREP done; waiting to start live ===")

    _sleep_until(start_at)
    arm_hour = target.strftime("%Y-%m-%dT%H")
    os.environ["BOARD_ARM_AFTER_HOUR"] = arm_hour
    _log(f"=== START live early; arm only after {arm_hour} ===")
    _start_live()
    _log("=== start issued (BT fill later at :05 compare) ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
