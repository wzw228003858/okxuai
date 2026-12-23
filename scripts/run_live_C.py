#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strategy C live — DISABLED (kicked 2026-10-01).

C recommend / BT ledger remain; live only runs A.
Usage (will exit): python scripts/run_live_C.py
"""
from __future__ import annotations

import sys


def main() -> int:
    print(
        "实盘已踢出 C，仅保留 A。请用: python scripts/run_live_A.py",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
