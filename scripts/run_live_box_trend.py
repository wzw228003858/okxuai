#!/usr/bin/env python3
"""Live auto-trader: trend-box swing (CONFIRM_LIVE=yes). Separate from dense."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_box_trend import LiveBoxTrendTrader, config_trend_from_recommend  # noqa: E402
from okxuai.lockfile import ProcessLock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402


def load_env() -> None:
    load_dotenv(app_root() / ".env", override=True)


def make_live_client() -> OkxClient:
    load_env()
    if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
        raise SystemExit("拒绝实盘：请在 .env 设置 CONFIRM_LIVE=yes")
    key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY")
    secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET")
    phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
    if not (key and secret and phrase):
        raise SystemExit("缺少实盘 API 密钥")
    return OkxClient(
        key, secret, phrase, base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com", demo=False
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="OKXUAI live TREND-box trader (not dense)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=20.0)
    ap.add_argument("--no-lock", action="store_true")
    args = ap.parse_args()

    root = app_root()
    (root / "runs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_box_trend.log", encoding="utf-8"),
        ],
    )
    load_env()
    cfg = config_trend_from_recommend(
        dry_run=bool(args.dry_run),
        poll_sec=float(args.poll),
        inst_id=os.getenv("INST_ID") or "XAU-USDT-SWAP",
    )

    lock = None
    if not args.no_lock and not args.once:
        lock = ProcessLock(root / "runs" / "live_box_trend.lock")
        lock.acquire()

    if args.dry_run:
        client = OkxClient("x", "y", "z", demo=False)
    else:
        client = make_live_client()

    trader = LiveBoxTrendTrader(client, cfg)
    stop = {"flag": False}

    def _sig(signum, _f):  # noqa: ANN001
        logging.warning("signal %s", signum)
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig)
        except Exception:
            pass

    try:
        if args.once:
            print(json_dump := __import__("json").dumps(trader.tick(), indent=2, ensure_ascii=False))
            return 0
        trader.run_forever(stop_flag=lambda: stop["flag"])
        return 0
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
