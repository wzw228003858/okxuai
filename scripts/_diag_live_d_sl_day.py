# -*- coding: utf-8 -*-
"""List D-book stop-loss closes for a BJ day (positions-history + log)."""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.client import OkxClient  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = sys.argv[1] if len(sys.argv) > 1 else (
    datetime.now(tz=BJ) - timedelta(days=1)
).strftime("%Y-%m-%d")
LOG = ROOT / "runs" / "live_board_D.log"
ACCOUNTS = ["D_czd", "D_dl", "D_ry", "D_wl", "D_wzwzh"]


def _client(stem: str) -> OkxClient:
    raw = {
        str(k): str(v)
        for k, v in dotenv_values(ROOT / "accounts" / f"{stem}.env").items()
        if k and v is not None
    }
    return OkxClient(
        api_key=(raw.get("OKX_LIVE_API_KEY") or raw.get("OKX_API_KEY") or "").strip(),
        api_secret=(
            raw.get("OKX_LIVE_API_SECRET") or raw.get("OKX_API_SECRET") or ""
        ).strip(),
        passphrase=(
            raw.get("OKX_LIVE_API_PASSPHRASE")
            or raw.get("OKX_API_PASSPHRASE")
            or raw.get("OKX_PASSPHRASE")
            or ""
        ).strip(),
        base_url=(raw.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=(raw.get("OKX_MODE") or "live").strip().lower() == "demo",
    )


def _bj(ms: int | str | None) -> str:
    t = int(ms or 0)
    if t > 10_000_000_000:
        t = t / 1000.0
    return datetime.fromtimestamp(t, tz=BJ).strftime("%H:%M:%S")


def _day_bounds() -> tuple[int, int]:
    d0 = datetime.strptime(DAY, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = d0 + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def _hist(cli: OkxClient, t0: int, t1: int) -> list[dict]:
    out: list[dict] = []
    after = None
    for _ in range(10):
        kw: dict = {"inst_type": "SWAP", "limit": 100}
        if after:
            kw["after"] = after
        rows = (cli.get_positions_history(**kw) or {}).get("data") or []
        if not rows:
            break
        stop = False
        for r in rows:
            ts = int(r.get("uTime") or r.get("cTime") or 0)
            if ts and ts < t0:
                stop = True
                continue
            if t0 <= ts < t1:
                out.append(r)
        after = rows[-1].get("uTime") or rows[-1].get("cTime")
        if stop or not after:
            break
    out.sort(key=lambda r: int(r.get("uTime") or r.get("cTime") or 0))
    return out


def _ret(r: dict) -> float | None:
    try:
        o = float(r.get("openAvgPx") or 0)
        c = float(r.get("closeAvgPx") or 0)
        if o <= 0 or c <= 0:
            return None
        d = str(r.get("direction") or "")
        if d == "long":
            return (c - o) / o
        if d == "short":
            return (o - c) / o
    except Exception:
        return None
    return None


def _log_sl_events() -> list[tuple[str, str]]:
    """(bj_hhmmss, inst) from close resolve -> SL."""
    if not LOG.is_file():
        return []
    pat = re.compile(
        rf"^{DAY} (?P<ts>\d{{2}}:\d{{2}}:\d{{2}}).*close resolve (?P<inst>\S+) -> SL"
    )
    out = []
    with LOG.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = pat.search(line)
            if m:
                out.append((m.group("ts"), m.group("inst")))
    return out


def main() -> int:
    t0, t1 = _day_bounds()
    print(f"day={DAY} BJ  SL from positions-history (ret<=-8% or liq) + log SL resolves\n")
    log_sl = _log_sl_events()
    print(f"log close-resolve SL events n={len(log_sl)}")
    for ts, inst in log_sl:
        print(f"  {ts} {inst}")
    print()

    total_n = 0
    total_pnl = 0.0
    for stem in ACCOUNTS:
        cli = _client(stem)
        hist = _hist(cli, t0, t1)
        sls = []
        for r in hist:
            typ = str(r.get("type") or "")
            ret = _ret(r)
            pnl = float(r.get("realizedPnl") or r.get("pnl") or 0)
            # type 3/4 = liquidation; ~10% adverse = SL band
            is_liq = typ in ("3", "4")
            is_sl_band = ret is not None and ret <= -0.08
            if is_liq or is_sl_band:
                sls.append((r, ret, pnl, is_liq))
        print(f"======== {stem}  closed={len(hist)}  SL-like={len(sls)} ========")
        if not sls:
            print("  (none)")
            print()
            continue
        for r, ret, pnl, is_liq in sls:
            total_n += 1
            total_pnl += pnl
            tag = "liq" if is_liq else "SL~10%"
            print(
                f"  {_bj(r.get('cTime'))}->{_bj(r.get('uTime'))} "
                f"{r.get('instId')} {r.get('direction')} {tag} "
                f"open={r.get('openAvgPx')} close={r.get('closeAvgPx')} "
                f"ret={None if ret is None else round(ret * 100, 2)}% "
                f"pnl={pnl:.2f} pos={r.get('closedPos') or r.get('openMaxPos')}"
            )
        print(f"  SL-like pnl sum={sum(x[2] for x in sls):.2f}")
        print()
    print(f"ALL SL-like n={total_n} pnl_sum={total_pnl:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
