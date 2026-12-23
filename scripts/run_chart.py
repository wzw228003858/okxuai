#!/usr/bin/env python3
"""Start OKXUAI chart web UI (okai-style Lightweight Charts)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.chart_server import run_forever  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="OKXUAI Charts")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    run_forever(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
