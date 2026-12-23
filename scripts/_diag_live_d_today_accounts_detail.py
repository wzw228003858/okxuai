#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-account BJ-today D entries from OKX positions-history + log size plans."""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import dotenv_values  # noqa: E402
from okxuai.client import OkxClient  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = datetime.now(tz=BJ).strftime("%Y-%m-%d")
LOG = ROOT / "runs" / "live_board_D.log"
ACCOUNTS = ["D_czd", "D_dl", "D_ry", "D_wl", "D_wzwzh"]


def _client(stem: str) -> OkxClient:
    env_path = ROOT / "accounts" / f"{stem}.env"
    raw = {str(k): str(v) for k, v in dotenv_values(env_path).items() if k and v is not None}
    key = (raw.get("OKX_LIVE_API_KEY") or raw.get("OKX_API_KEY") or "").strip()
    secret = (raw.get("OKX_LIVE_API_SECRET") or raw.get("OKX_API_SECRET") or "").strip()
    phrase = (
        raw.get("OKX_LIVE_API_PASSPHRASE")
        or raw.get("OKX_API_PASSPHRASE")
        or raw.get("OKX_PASSPHRASE")
        or ""
    ).strip()
    if not (key and secret and phrase):
        raise SystemExit(f"missing keys in {env_path}")
    demo = (raw.get("OKX_MODE") or "live").strip().lower() == "demo"
    return OkxClient(
        api_key=key,
        api_secret=secret,
        passphrase=phrase,
        base_url=(raw.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=demo,
    )


def _bj_ms(ts_ms: int | str) -> str:
    t = int(ts_ms)
    if t > 10_000_000_000:
        t = t / 1000.0
    return datetime.fromtimestamp(t, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def _day_start_ms() -> int:
    d0 = datetime.strptime(DAY, "%Y-%m-%d").replace(tzinfo=BJ)
    return int(d0.timestamp() * 1000)


def _log_size_plans() -> list[dict]:
    if not LOG.is_file():
        return []
    out = []
    size_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] size plan session=(?P<sess>{DAY}_h\d+) "
        r".*eq=(?P<eq>[0-9.]+) sleeve=(?P<sleeve>[0-9.]+) free=(?P<free>[0-9.]+) "
        r"locked=(?P<locked>[0-9.]+).*pending=(?P<pending>\d+) held=(?P<held>\[[^\]]*\]) "
        r"margins=(?P<margins>\{.*\})"
    )
    with LOG.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = size_re.match(line.rstrip())
            if m:
                out.append(m.groupdict())
    return out


def _match_plans(plans: list[dict], eq_now: float, eq_open_guess: float | None) -> list[dict]:
    """Match size plans whose eq is near this account's day-open equity."""
    # Prefer plans where abs(plan.eq - guess) is small
    hits = []
    for p in plans:
        pe = float(p["eq"])
        for ref in (eq_open_guess, eq_now):
            if ref is None:
                continue
            if abs(pe - float(ref)) < 1.5 or abs(pe - float(ref)) / max(float(ref), 1) < 0.02:
                hits.append(p)
                break
    # unique by sess+eq
    seen = set()
    uniq = []
    for h in hits:
        k = (h["sess"], h["eq"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(h)
    return uniq


def main() -> int:
    plans = _log_size_plans()
    day0 = _day_start_ms()
    print(f"day={DAY} BJ  accounts={','.join(ACCOUNTS)}\n")

    for stem in ACCOUNTS:
        print(f"======== {stem} ========")
        try:
            cli = _client(stem)
        except SystemExit as e:
            print(f"  skip: {e}")
            continue
        try:
            bal = cli.request("GET", "/api/v5/account/balance")
            details = (bal.get("data") or [{}])[0]
            total_eq = float(details.get("totalEq") or 0)
            avail = None
            for d in details.get("details") or []:
                if str(d.get("ccy") or "").upper() == "USDT":
                    avail = float(d.get("availEq") or d.get("availBal") or 0)
                    break
        except Exception as e:
            print(f"  balance err: {e}")
            total_eq = -1.0
            avail = None

        try:
            pos = cli.request("GET", "/api/v5/account/positions", {"instType": "SWAP"})
            open_pos = [
                p
                for p in (pos.get("data") or [])
                if abs(float(p.get("pos") or 0)) > 0
            ]
        except Exception as e:
            print(f"  positions err: {e}")
            open_pos = []

        hist: list[dict] = []
        try:
            # newest first; paginate if needed
            after = None
            for _ in range(5):
                kw = {"inst_type": "SWAP", "limit": 100}
                if after:
                    kw["after"] = after
                resp = cli.get_positions_history(**kw)
                rows = resp.get("data") or []
                if not rows:
                    break
                stop = False
                for r in rows:
                    # cTime / uTime / createdTime variants
                    ts = int(r.get("uTime") or r.get("cTime") or 0)
                    if ts and ts < day0:
                        stop = True
                        continue
                    if ts and ts >= day0:
                        hist.append(r)
                after = rows[-1].get("uTime") or rows[-1].get("cTime")
                if stop or not after:
                    break
        except Exception as e:
            print(f"  hist err: {e}")

        # Sort oldest first
        hist.sort(key=lambda r: int(r.get("cTime") or r.get("uTime") or 0))

        # Guess day-open eq from first size plan match by walking hist pnl backward from now
        # Use log: find entered tick eq for this account from log
        eq_open = None
        tick_re = re.compile(
            rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] tick book=D account={re.escape(stem)} "
            r"action=(?P<action>\S+) open=(?P<open>\d+) eq=(?P<eq>[0-9.]+)"
        )
        if LOG.is_file():
            with LOG.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    m = tick_re.match(line.rstrip())
                    if not m:
                        continue
                    if eq_open is None and m.group("ts").startswith("00:00"):
                        eq_open = float(m.group("eq"))
                        break

        matched = _match_plans(plans, total_eq, eq_open)
        print(f"  totalEq={total_eq:.4f}  availEq={avail}  open_pos={len(open_pos)}")
        if eq_open is not None:
            print(f"  eq@00:00≈{eq_open:.2f}  Δday≈{total_eq - eq_open:+.2f}")
        if open_pos:
            for p in open_pos:
                print(
                    f"  HOLD {p.get('instId')} pos={p.get('pos')} "
                    f"avgPx={p.get('avgPx')} upl={p.get('upl')} mgn={p.get('margin')}"
                )
        print("  size plans (log, eq-matched):")
        if not matched:
            print("    (none matched)")
        for p in matched:
            print(
                f"    {p['ts']} {p['sess']} eq={p['eq']} sleeve={p['sleeve']} "
                f"free={p['free']} locked={p['locked']} pending={p['pending']} "
                f"held={p['held']}"
            )
            print(f"      margins={p['margins']}")

        print(f"  closed legs today (positions-history n={len(hist)}):")
        if not hist:
            print("    (none)")
        pnl_sum = 0.0
        for r in hist:
            inst = r.get("instId")
            direction = r.get("direction")  # long/short
            otype = r.get("type")  # 1 close long, 2 close short, ...
            open_px = r.get("openAvgPx")
            close_px = r.get("closeAvgPx")
            pnl = float(r.get("realizedPnl") or r.get("pnl") or 0)
            pnl_sum += pnl
            c_ts = r.get("cTime") or r.get("uTime")
            u_ts = r.get("uTime") or r.get("cTime")
            pos = r.get("closedPos") or r.get("openMaxPos") or r.get("pos")
            print(
                f"    {_bj_ms(c_ts)}→{_bj_ms(u_ts)} {inst} {direction or otype} "
                f"pos={pos} open={open_px} close={close_px} pnl={pnl:.4f}"
            )
        print(f"  hist_pnl_sum≈{pnl_sum:.4f}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
