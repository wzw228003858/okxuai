# -*- coding: utf-8 -*-
"""Same h60 sleeve continuous year, with the compact candle reload cache.

Writes a separate tag so the already-running slv06 job can finish on its own files.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _bt_probe_bj01_h60_sleeve06_cont_oct25_sep26 as probe  # noqa: E402

probe.TAG = "A_bj01_h60_slv06c"
probe.OUT = probe.FLOW / "F_probe_bj01_h60_sleeve06_cont_cache_oct25_sep26.json"
probe.DAILY_OUT = probe.FLOW / "F_probe_bj01_h60_sleeve06_cont_cache_oct25_sep26_daily.csv"


if __name__ == "__main__":
    probe.main()
