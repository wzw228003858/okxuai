#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strategy D live — 打板基线 (bj01_sm08L)。

Loads accounts/D*.env（正手）以及 accounts/A*.env（同栈反手）。
只开这一份进程即可；不要再开 run_live_A.py。
Usage: python scripts/run_live_D.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_live_book import run_book  # noqa: E402


def main() -> int:
    return run_book("D")


if __name__ == "__main__":
    raise SystemExit(main())
