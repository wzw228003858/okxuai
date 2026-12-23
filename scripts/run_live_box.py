#!/usr/bin/env python3
"""Live auto-trader: XAU box-dense TP6 (requires CONFIRM_LIVE=yes)."""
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
from okxuai.live_box_dense import LiveBoxDenseTrader, config_from_recommend  # noqa: E402
from okxuai.lockfile import ProcessLock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402


def load_env() -> None:
    load_dotenv(app_root() / ".env", override=True)


def make_live_client() -> OkxClient:
    load_env()
    if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
        raise SystemExit(
            "拒绝实盘：请在 .env 设置 CONFIRM_LIVE=yes（你已明确要求自动下单后再开）。"
        )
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
    ap = argparse.ArgumentParser(description="OKXUAI live box-dense auto trader")
    ap.add_argument("--dry-run", action="store_true", help="只计算/打印，不下单")
    ap.add_argument("--once", action="store_true", help="只跑一轮")
    ap.add_argument("--poll", type=float, default=20.0, help="轮询秒数")
    ap.add_argument("--max-lots", type=int, default=None)
    ap.add_argument("--lever", type=float, default=None)
    ap.add_argument("--max-margin", type=float, default=None, help="覆盖 MAX_MARGIN_USDT")
    ap.add_argument("--no-box-sl", action="store_true", help="不挂破箱交易所 SL")
    ap.add_argument("--overlay", action="store_true", help="强制开启趋势叠加")
    ap.add_argument("--no-overlay", action="store_true", help="关闭趋势叠加，仅密集")
    ap.add_argument("--skip-preflight", action="store_true")
    ap.add_argument("--no-lock", action="store_true", help="跳过单实例锁（不推荐）")
    args = ap.parse_args()

    root = app_root()
    (root / "runs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_box_dense.log", encoding="utf-8"),
        ],
    )

    load_env()
    max_margin = args.max_margin
    if max_margin is None:
        try:
            max_margin = float(os.getenv("MAX_MARGIN_USDT") or 300)
        except ValueError:
            max_margin = 300.0

    overlay = None
    if args.overlay:
        overlay = True
    elif args.no_overlay:
        overlay = False

    cfg = config_from_recommend(
        dry_run=bool(args.dry_run),
        poll_sec=float(args.poll),
        max_lots=args.max_lots,
        lever=args.lever,
        inst_id=os.getenv("INST_ID") or "XAU-USDT-SWAP",
        max_margin_usdt=float(max_margin),
        attach_box_sl=not args.no_box_sl,
        overlay_enabled=overlay,
    )

    lock: ProcessLock | None = None
    if not args.no_lock and not args.once:
        lock = ProcessLock(root / "runs" / "live_box_dense.lock")
        lock.acquire()
        logging.info("lock acquired pid=%s", os.getpid())

    if args.dry_run:
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
        client = OkxClient(key, secret, phrase, demo=False)
    else:
        client = make_live_client()

    trader = LiveBoxDenseTrader(client, cfg)
    logging.info(
        "config lever=%s step=%s tp=%s max_lots=%s margin_cap=%s box_sl=%s overlay=%s dry=%s",
        cfg.lever,
        cfg.step,
        cfg.take_profit,
        cfg.max_lots,
        cfg.max_margin_usdt,
        cfg.attach_box_sl,
        cfg.overlay_enabled,
        cfg.dry_run,
    )

    if not args.skip_preflight:
        try:
            trader.preflight()
        except Exception as e:
            logging.error("preflight failed: %s", e)
            if lock:
                lock.release()
            return 2

    stop = {"flag": False}

    def _handle_sig(signum, _frame) -> None:  # noqa: ANN001
        logging.warning("signal %s received — graceful stop", signum)
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_sig)
        except Exception:
            pass

    try:
        if args.once:
            out = trader.tick()
            print(out)
            return 0
        trader.run_forever(stop_flag=lambda: stop["flag"])
        return 0
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
