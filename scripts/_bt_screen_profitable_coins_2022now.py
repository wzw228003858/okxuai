#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coin screen from 2022-01-01 to now (same engine as 1y compound screen)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_screen_profitable_coins_1y as s  # noqa: E402

BJ = timezone(timedelta(hours=8))
START = datetime(2022, 1, 1, tzinfo=BJ)

s.OUT_JSON = s.OUT_DIR / "screen_profitable_coins_2022now_compound.json"
s.OUT_TXT = s.OUT_DIR / "screen_profitable_coins_2022now_compound.txt"
s.OUT_CSV = s.OUT_DIR / "screen_profitable_coins_2022now_compound.csv"


def main() -> int:
    # Monkeypatch window in main by wrapping simulate path via DAYS override:
    # compute days from START to now so s.main() window matches.
    now = datetime.now(BJ)
    s.DAYS = max(1, int((now - START).total_seconds() // 86400))
    return s.main()


if __name__ == "__main__":
    raise SystemExit(main())
