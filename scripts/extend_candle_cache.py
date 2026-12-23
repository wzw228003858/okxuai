#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extend local OKX candle caches backward (resumable).

Examples:
  python scripts/extend_candle_cache.py
  python scripts/extend_candle_cache.py --days 420 --inst XAU-USDT-SWAP --bar 1m
  python scripts/extend_candle_cache.py --days 420 --all
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# load .env for OKX_BASE_URL / proxies if present
_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

from okxuai.history import (  # noqa: E402
    bar_ms,
    candle_store_path,
    extend_stored_candles,
    load_stored_candles,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)


DEFAULT_JOBS = [
    ("XAU-USDT-SWAP", "1m"),
    ("XAU-USDT-SWAP", "15m"),
    ("XAU-USDT-SWAP", "1H"),
    ("ETH-USDT-SWAP", "1m"),
]


def summarize(inst: str, bar: str) -> str:
    rows = load_stored_candles(inst, bar)
    if not rows:
        return f"{inst} {bar}: empty"
    ms = bar_ms(bar)
    days = len(rows) * ms / 86_400_000
    return (
        f"{inst} {bar}: n={len(rows)} days≈{days:.1f} "
        f"path={candle_store_path(inst, bar)}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Extend local candle cache")
    ap.add_argument("--days", type=float, default=420.0, help="target history days (default 420≈14m)")
    ap.add_argument("--inst", type=str, default="", help="single instId")
    ap.add_argument("--bar", type=str, default="", help="single bar e.g. 1m")
    ap.add_argument("--all", action="store_true", help="extend default XAU+ETH set")
    ap.add_argument("--pause", type=float, default=0.08)
    args = ap.parse_args()

    if args.inst and args.bar:
        jobs = [(args.inst, args.bar)]
    elif args.all or not (args.inst or args.bar):
        # default: lengthen XAU 1m (short today); keep others in sync
        jobs = DEFAULT_JOBS if args.all else [("XAU-USDT-SWAP", "1m")]
    else:
        print("need both --inst and --bar, or --all / defaults", file=sys.stderr)
        return 2

    print(f"target_days={args.days}", flush=True)
    for inst, bar in jobs:
        print("BEFORE", summarize(inst, bar), flush=True)
        t0 = time.time()
        extend_stored_candles(inst, bar, target_days=args.days, pause=args.pause)
        print(f"AFTER  {summarize(inst, bar)} elapsed={time.time()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
