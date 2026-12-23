#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Same coin screen as 1y compound, but last ~730 days (2y)."""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

# Patch constants on the 1y module before executing main.
import _bt_screen_profitable_coins_1y as s  # noqa: E402

s.DAYS = 730
s.OUT_JSON = s.OUT_DIR / "screen_profitable_coins_2y_compound.json"
s.OUT_TXT = s.OUT_DIR / "screen_profitable_coins_2y_compound.txt"
s.OUT_CSV = s.OUT_DIR / "screen_profitable_coins_2y_compound.csv"

if __name__ == "__main__":
    raise SystemExit(s.main())
