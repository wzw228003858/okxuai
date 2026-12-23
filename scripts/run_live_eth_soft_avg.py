#!/usr/bin/env python3
"""Live ETH soft-avg — weekend-only frequent small TP (CONFIRM_LIVE=yes)."""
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
from okxuai.live_eth_soft_avg import LiveEthSoftAvgTrader, config_from_recommend  # noqa: E402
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
        key,
        secret,
        phrase,
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=False,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="OKXUAI live ETH soft-avg (weekend)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=None)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--skip-preflight", action="store_true")
    ap.add_argument("--allow-weekday", action="store_true", help="关闭周末门控（调试用）")
    args = ap.parse_args()

    root = app_root()
    (root / "runs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_eth_soft_avg.log", encoding="utf-8"),
        ],
    )
    load_env()
    ov: dict = {"dry_run": bool(args.dry_run)}
    if args.poll is not None:
        ov["poll_sec"] = float(args.poll)
    if args.allow_weekday:
        ov["weekend_only"] = False
    margin = os.getenv("MAX_MARGIN_USDT")
    if margin and float(margin) > 0:
        ov["max_margin_usdt"] = float(margin)
        ov["seed_equity"] = float(margin)
    cfg = config_from_recommend(**ov)

    lock = None
    if not args.no_lock and not args.once:
        lock = ProcessLock(root / "runs" / "live_eth_soft_avg.lock")
        lock.acquire()
        logging.info("lock acquired pid=%s", os.getpid())

    if args.dry_run:
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
        client = OkxClient(key, secret, phrase, demo=False)
    else:
        client = make_live_client()

    trader = LiveEthSoftAvgTrader(client, cfg)
    logging.info(
        "config inst=%s lever=%s soft_tp=%s add=%s max_adds=%s margin=%s weekend=%s dry=%s",
        cfg.inst_id,
        cfg.lever,
        cfg.soft_tp,
        cfg.add_pts,
        cfg.max_adds,
        cfg.max_margin_usdt,
        cfg.weekend_only,
        cfg.dry_run,
    )

    if not args.skip_preflight and not args.dry_run:
        try:
            checks = trader.preflight()
            eq_ok = next((c for c in checks if c["name"] == "equity"), None)
            if eq_ok and not eq_ok.get("ok"):
                logging.error(
                    "preflight equity too low (%.4f). 请先充入约 500U 到交易账户。",
                    float(eq_ok.get("detail") or 0),
                )
                if lock:
                    lock.release()
                return 3
        except Exception as e:
            logging.error("preflight failed: %s", e)
            if lock:
                lock.release()
            return 2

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
            out = trader.tick()
            print(out)
            return 0
        logging.info(
            "live start inst=%s lever=%s dry=%s poll=%ss weekend_only=%s",
            cfg.inst_id,
            cfg.lever,
            cfg.dry_run,
            cfg.poll_sec,
            cfg.weekend_only,
        )
        trader.run_forever(stop_flag=lambda: stop["flag"])
        return 0
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
