#!/usr/bin/env python3
"""Live structure auto-trader (per-kind strategies)."""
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
from okxuai.live_structure import LiveStructureTrader, config_structure_from_recommend  # noqa: E402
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
    ap = argparse.ArgumentParser(description="OKXUAI live structure trader")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=20.0)
    ap.add_argument("--no-15m", action="store_true")
    ap.add_argument("--max-margin", type=float, default=None)
    ap.add_argument("--skip-preflight", action="store_true")
    ap.add_argument("--no-lock", action="store_true")
    args = ap.parse_args()

    root = app_root()
    (root / "runs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_structure.log", encoding="utf-8"),
        ],
    )

    load_env()
    # None → keep recommend (0 = full avail equity ≈ seed 268U).
    # Explicit 0 from env/CLI must NOT fall through to 300.
    max_margin: float | None = args.max_margin
    if max_margin is None:
        raw = os.getenv("MAX_MARGIN_USDT")
        if raw is not None and str(raw).strip() != "":
            try:
                max_margin = float(raw)
            except ValueError:
                max_margin = None

    ov: dict = {
        "dry_run": bool(args.dry_run),
        "poll_sec": float(args.poll),
        "use_15m_assist": not args.no_15m,
        "inst_id": os.getenv("INST_ID") or "XAU-USDT-SWAP",
    }
    if max_margin is not None:
        ov["max_margin_usdt"] = float(max_margin)
    cfg = config_structure_from_recommend(**ov)

    lock: ProcessLock | None = None
    if not args.no_lock and not args.once:
        lock = ProcessLock(root / "runs" / "live_structure.lock")
        lock.acquire()
        logging.info("lock acquired pid=%s", os.getpid())

    if args.dry_run:
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
        client = OkxClient(key, secret, phrase, demo=False)
    else:
        client = make_live_client()

    trader = LiveStructureTrader(client, cfg)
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
        logging.warning("signal %s — stop", signum)
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_sig)
        except Exception:
            pass

    try:
        if args.once:
            out = trader.tick()
            print(json_dumps(out))
            return 0
        trader.run_forever(stop_flag=lambda: stop["flag"])
        return 0
    finally:
        if lock:
            lock.release()


def json_dumps(obj: object) -> str:
    import json

    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


if __name__ == "__main__":
    raise SystemExit(main())
