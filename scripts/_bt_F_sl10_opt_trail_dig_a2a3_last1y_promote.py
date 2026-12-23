#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""last1y confirm: top trail dig winners (a3 neighborhood)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

# Force full last1y (no until cap)
os.environ.pop("BT_UNTIL_DAY", None)
os.environ.setdefault("BT_WORKERS", "4")

import _bt_F_sl10_opt_trail_dig_a2a3_last1y as dig  # noqa: E402

dig.UNTIL_DAY = ""
dig._win = "last1y"
dig.TAG = f"F_sl10_trail_dig_a2a3_precise1m_eq{int(dig.EQ0)}_last1y"
dig.OUT = dig.FLOW / f"{dig.TAG}.json"
dig.TXT = dig.FLOW / f"{dig.TAG}.txt"
dig.VARIANTS = [
    ("a3g05_r8", dig._c(trail_arm=0.03, trail_gap=0.005, board_rank_h=8)),
    ("a3g05_r4", dig._c(trail_arm=0.03, trail_gap=0.005, board_rank_h=4)),
    ("a3g05_r12", dig._c(trail_arm=0.03, trail_gap=0.005, board_rank_h=12)),
    ("a3g05", dig._c(trail_arm=0.03, trail_gap=0.005, board_rank_h=6)),
    ("a35g05", dig._c(trail_arm=0.035, trail_gap=0.005)),
    ("a2g05", dig._c(trail_arm=0.02, trail_gap=0.005)),
    (
        "rc_r6_tp3",
        dig._c(tp=0.03, trail_arm=0.0, trail_cool_h=0.0, board_rank_h=6),
    ),
]

if __name__ == "__main__":
    raise SystemExit(dig.main())
