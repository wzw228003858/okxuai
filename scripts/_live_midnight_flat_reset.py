#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Midnight reset: flatten A/C live positions + clear sticky state for independent recon parity.

Stops live A/C, market-closes all USDT-SWAP, resets board state to cold day-open
(empty legs, no cool/tight/hedge sticky), sets day_start_eq to post-flat equity,
restarts live, exits 0.

  python scripts/_live_midnight_flat_reset.py
  python scripts/_live_midnight_flat_reset.py --dry-run
  python scripts/_live_midnight_flat_reset.py --no-restart   # flat+clear only
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import dotenv_values  # noqa: E402

from okxuai.client import OkxClient  # noqa: E402

BJ = timezone(timedelta(hours=8))
ACCOUNTS = ("A_wzwzh", "C_wzw")
LOG = ROOT / "runs" / "bt_flows" / "live_midnight_flat_reset.log"


def _log(msg: str) -> None:
    line = f"{datetime.now(BJ).strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _client(account: str) -> OkxClient:
    env_path = ROOT / "accounts" / f"{account}.env"
    if not env_path.exists():
        raise FileNotFoundError(env_path)
    raw = dotenv_values(env_path)
    env = {str(k).lstrip("\ufeff"): str(v) for k, v in raw.items() if k and v is not None}
    key = (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()
    secret = (env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or "").strip()
    phrase = (
        env.get("OKX_LIVE_API_PASSPHRASE")
        or env.get("OKX_API_PASSPHRASE")
        or env.get("OKX_LIVE_PASSPHRASE")
        or env.get("OKX_PASSPHRASE")
        or ""
    ).strip()
    if not (key and secret and phrase):
        raise RuntimeError(f"{account}: missing OKX credentials")
    demo = str(env.get("OKX_DEMO") or env.get("DEMO") or "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    return OkxClient(api_key=key, api_secret=secret, passphrase=phrase, demo=demo)


def _positions(cli: OkxClient) -> list[dict]:
    resp = cli.get_positions(inst_type="SWAP")
    rows = list(resp.get("data") or []) if isinstance(resp, dict) else list(resp or [])
    out: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            pos = float(r.get("pos") or 0)
        except Exception:
            pos = 0.0
        if abs(pos) < 1e-12:
            continue
        inst = str(r.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        side = str(r.get("posSide") or "").lower()
        if side not in {"long", "short"}:
            side = "long" if pos > 0 else "short"
        out.append({"inst": inst, "side": side, "sz": abs(pos), "raw": r})
    return out


def _equity(cli: OkxClient) -> float:
    try:
        resp = cli.get_balance()
        data = (resp.get("data") or [{}])[0] if isinstance(resp, dict) else {}
        te = data.get("totalEq")
        if te is not None and str(te) != "":
            return float(te)
        for d in data.get("details") or []:
            if str(d.get("ccy") or "").upper() == "USDT":
                for k in ("eq", "cashBal", "availBal"):
                    if d.get(k) not in (None, ""):
                        return float(d[k])
    except Exception as e:
        _log(f"WARN get_balance: {e}")
    return 0.0


def _pos_mode(cli: OkxClient) -> str:
    try:
        resp = cli.get_account_config() if hasattr(cli, "get_account_config") else None
        if resp is None:
            # fallback common path
            resp = cli.request("GET", "/api/v5/account/config")
        rows = list((resp or {}).get("data") or [])
        if rows:
            return str(rows[0].get("posMode") or "net_mode")
    except Exception:
        pass
    return "long_short_mode"  # A/C hedge books typically long/short


def _cancel_pending(cli: OkxClient, account: str) -> None:
    """Best-effort cancel open orders + algo (SL/TP) so restart doesn't inherit ghosts."""
    try:
        resp = cli.request("GET", "/api/v5/trade/orders-pending", params={"instType": "SWAP"})
        rows = list((resp or {}).get("data") or [])
        for o in rows:
            inst = str(o.get("instId") or "")
            oid = str(o.get("ordId") or "")
            if not inst or not oid:
                continue
            try:
                cli.request(
                    "POST",
                    "/api/v5/trade/cancel-order",
                    body={"instId": inst, "ordId": oid},
                    retries=1,
                )
                _log(f"{account}: cancel order {inst} {oid}")
            except Exception as e:
                _log(f"{account}: WARN cancel order {inst}: {e}")
    except Exception as e:
        _log(f"{account}: WARN list pending orders: {e}")
    try:
        resp = cli.request(
            "GET",
            "/api/v5/trade/orders-algo-pending",
            params={"instType": "SWAP", "ordType": "conditional"},
        )
        rows = list((resp or {}).get("data") or [])
        # also try oco
        try:
            resp2 = cli.request(
                "GET",
                "/api/v5/trade/orders-algo-pending",
                params={"instType": "SWAP", "ordType": "oco"},
            )
            rows.extend(list((resp2 or {}).get("data") or []))
        except Exception:
            pass
        for a in rows:
            inst = str(a.get("instId") or "")
            aid = str(a.get("algoId") or "")
            if not inst or not aid:
                continue
            try:
                cli.request(
                    "POST",
                    "/api/v5/trade/cancel-algos",
                    body=[{"instId": inst, "algoId": aid}],
                    retries=1,
                )
                _log(f"{account}: cancel algo {inst} {aid}")
            except Exception as e:
                _log(f"{account}: WARN cancel algo {inst}: {e}")
    except Exception as e:
        _log(f"{account}: WARN list algo: {e}")


def _flat_account(account: str, *, dry: bool) -> float:
    cli = _client(account)
    mode = _pos_mode(cli)
    hedge = mode == "long_short_mode"
    _log(f"{account}: posMode={mode}")
    if not dry:
        _cancel_pending(cli, account)
    pos = _positions(cli)
    _log(f"{account}: open n={len(pos)} {[p['inst'].split('-')[0]+':'+p['side'] for p in pos]}")
    if dry:
        eq = _equity(cli)
        _log(f"{account}: DRY skip close equity≈{eq:.4f}")
        return eq
    for attempt in range(1, 4):
        pos = _positions(cli)
        if not pos:
            break
        _log(f"{account}: close attempt {attempt} n={len(pos)}")
        for p in pos:
            inst, side = p["inst"], p["side"]
            try:
                kwargs: dict = {"mgn_mode": "cross", "auto_cancel": True}
                if hedge:
                    kwargs["pos_side"] = side
                cli.close_position(inst, **kwargs)
                _log(f"{account}: closed {inst} {side}")
            except Exception as e:
                _log(f"{account}: close_position fail {inst} {side}: {e}")
                try:
                    sz = float(p["sz"])
                    side_ord = "sell" if side == "long" else "buy"
                    body = {
                        "instId": inst,
                        "tdMode": "cross",
                        "side": side_ord,
                        "ordType": "market",
                        "sz": str(int(sz) if abs(sz - int(sz)) < 1e-9 else sz),
                        "reduceOnly": True,
                    }
                    if hedge:
                        body["posSide"] = side
                    cli.request("POST", "/api/v5/trade/order", body=body, retries=1)
                    _log(f"{account}: market reduce {inst} {side}")
                except Exception as e2:
                    _log(f"{account}: FAIL reduce {inst}: {e2}")
            time.sleep(0.25)
        time.sleep(1.0)
    left = _positions(cli)
    if left:
        _log(f"{account}: ERROR still open after retries {[x['inst'] for x in left]}")
    else:
        _log(f"{account}: flat OK")
    _cancel_pending(cli, account)
    eq = _equity(cli)
    _log(f"{account}: equity_after_flat={eq:.4f}")
    return eq


def _reset_state(account: str, eq: float, *, dry: bool) -> None:
    state_p = ROOT / "runs" / "accounts" / account / "live_board_crush_state.json"
    latest_p = ROOT / "runs" / "accounts" / account / "live_board_crush_latest.json"
    day_now = datetime.now(BJ).strftime("%Y-%m-%d")
    if not state_p.exists():
        _log(f"{account}: no state file")
        return
    raw = json.loads(state_p.read_text(encoding="utf-8"))
    # Keep day_key as *previous* day when possible so live's first tick runs natural
    # BJ day-roll (sets day_start_eq from live equity, clears sticky again).
    prev_key = str(raw.get("day_key") or "")
    if prev_key == day_now:
        # already new day in file — force roll by bumping back one calendar day label
        try:
            d0 = datetime.strptime(day_now, "%Y-%m-%d") - timedelta(days=1)
            prev_key = d0.strftime("%Y-%m-%d")
        except Exception:
            prev_key = ""
    # sticky → cold; leave day_key=prev so restart triggers day-roll
    clears = {
        "open_legs": [],
        "day_regime_tight": False,
        "hedge_flow_side": "",
        "hedge_flow_day": "",
        "sl_inst_cool_until": {},
        "trail_cool_until": {},
        "consec_sl_cool_until": 0,
        "consec_sl_streak": 0,
        "fills_ok_after": 0,
        "major_flat_short_cool_until": 0,
        "short_sl_board_cool_day": "",
        "major_block_day": "",
        "day_sl_count": 0,
        "close_resolve_pending": {},
        "tp_pullback_anchor": {},
        "funding_hedges": {},
        "fullbook_loss_blocked": False,
        "fullbook_loss_since": 0,
        "day_melted": False,
        "day_melt_unfreeze_n": 0,
        "session_sl_history": [],
        "session_track": {},
        "day_key": prev_key,
        # provisional; live day-roll overwrites with its eq_f
        "day_start_eq": float(eq) if eq > 0 else float(raw.get("day_start_eq") or 0),
        "day_peak_eq": float(eq) if eq > 0 else float(raw.get("day_peak_eq") or 0),
        "day_mark_eq": float(eq) if eq > 0 else float(raw.get("day_mark_eq") or 0),
        "btc_bj_day_open": 0.0,
        "btc_bj_day_open_key": "",
        "eth_bj_day_open": 0.0,
        "eth_bj_day_open_key": "",
        "last_action": "midnight_flat_reset",
        "last_error": "",
    }
    merged = dict(raw)
    merged.update(clears)
    _log(
        f"{account}: state reset keep_day_key={prev_key!r} (live will roll→{day_now}) "
        f"prov_dse={merged['day_start_eq']:.4f} open_legs=0 cools cleared"
    )
    if dry:
        return
    bak = state_p.with_suffix(state_p.suffix + f".pre_midnight_{day_now}.bak")
    bak.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state_p.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if latest_p.exists():
        try:
            lat = json.loads(latest_p.read_text(encoding="utf-8"))
            lat["day_start_eq"] = merged["day_start_eq"]
            lat["day_peak_eq"] = merged["day_peak_eq"]
            lat["day_sl_count"] = 0
            lat["legs"] = []
            lat["action"] = "midnight_flat_reset"
            lat["reason"] = "flat+clear for independent recon parity"
            lat["equity"] = float(eq) if eq > 0 else float(lat.get("equity") or 0)
            latest_p.write_text(
                json.dumps(lat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except Exception as e:
            _log(f"{account}: WARN patch latest: {e}")


def _kill_live() -> None:
    import ctypes

    # Find python running run_live_A / run_live_C
    try:
        import psutil  # type: ignore

        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = " ".join(p.info.get("cmdline") or [])
            except Exception:
                continue
            if "run_live_A.py" in cmd or "run_live_C.py" in cmd:
                _log(f"kill live pid={p.info['pid']} {cmd[:100]}")
                p.terminate()
                try:
                    p.wait(timeout=8)
                except Exception:
                    p.kill()
        return
    except Exception:
        pass
    # fallback PowerShell
    ps = (
        "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'run_live_[AC]\\.py' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }"
    )
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    _log(f"kill live via ps: {r.stdout.strip()} err={r.stderr.strip()[:200]}")


def _restart_live() -> None:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    for script, outn in (
        ("scripts/run_live_A.py", "live_A_restart_midnight"),
        ("scripts/run_live_C.py", "live_C_restart_midnight"),
    ):
        out = ROOT / "runs" / "bt_flows" / f"{outn}.out.log"
        err = ROOT / "runs" / "bt_flows" / f"{outn}.err.log"
        ok = False
        for attempt in range(1, 6):
            _log(f"restart {script} attempt={attempt}")
            # stale lock: if held by dead pid, ProcessLock usually free after kill
            proc = subprocess.Popen(
                [sys.executable, "-u", script],
                cwd=str(ROOT),
                env=env,
                stdout=out.open("a", encoding="utf-8"),
                stderr=err.open("a", encoding="utf-8"),
            )
            time.sleep(2.5)
            if proc.poll() is None:
                _log(f"restart OK pid={proc.pid} {script}")
                ok = True
                break
            # exited early — often lock; peek err
            try:
                tail = err.read_text(encoding="utf-8", errors="replace")[-400:]
            except Exception:
                tail = ""
            _log(f"restart died rc={proc.returncode} err_tail={tail!r}")
            time.sleep(2.0)
        if not ok:
            _log(f"ERROR failed to restart {script}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-restart", action="store_true", help="do not kill/restart live")
    ap.add_argument("--no-kill", action="store_true", help="do not kill live before flat")
    args = ap.parse_args()
    _log(
        f"START midnight flat+reset dry={args.dry_run} "
        f"kill={not args.no_kill} restart={not args.no_restart}"
    )
    if not args.no_kill and not args.dry_run:
        _kill_live()
        time.sleep(2)

    eqs: dict[str, float] = {}
    flat_ok = True
    for acct in ACCOUNTS:
        try:
            eqs[acct] = _flat_account(acct, dry=args.dry_run)
            if not args.dry_run:
                left = _positions(_client(acct))
                if left:
                    flat_ok = False
                    _log(f"{acct}: BLOCK restart — still open {left}")
        except Exception as e:
            _log(f"{acct}: FLAT ERROR {e}")
            eqs[acct] = 0.0
            flat_ok = False
        try:
            _reset_state(acct, eqs[acct], dry=args.dry_run)
        except Exception as e:
            _log(f"{acct}: STATE ERROR {e}")
            flat_ok = False

    if not flat_ok and not args.dry_run:
        _log("ABORT restart: not fully flat — fix manually")
        return 2

    if not args.no_restart and not args.dry_run:
        time.sleep(1)
        _restart_live()
        time.sleep(3)
        import subprocess as sp

        r = sp.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | "
                "Where-Object { $_.CommandLine -match 'run_live_[AC]\\.py' } | "
                "ForEach-Object { $_.ProcessId.ToString() + ' ' + $_.CommandLine }",
            ],
            capture_output=True,
            text=True,
        )
        _log(f"live procs:\n{r.stdout.strip() or '(none)'}")

    _log(f"DONE eqs={ {k: round(v, 4) for k, v in eqs.items()} }")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
