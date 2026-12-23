# -*- coding: utf-8 -*-
"""Refresh local USDT-SWAP 1H tips through now (persist)."""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from okxuai.history import ensure_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
cdir = ROOT / "data" / "candles"
insts: list[str] = []
for f in cdir.glob("*_USDT_SWAP_1H.json"):
    parts = f.stem.split("_")
    if len(parts) < 4 or parts[-3:] != ["USDT", "SWAP", "1H"]:
        continue
    name = "_".join(parts[:-3])
    insts.append(f"{name}-USDT-SWAP")
print("insts", len(insts), flush=True)


def one(inst: str) -> str:
    ensure_candles(inst, "1H", limit=150, refresh_tip=True, tip_limit=150)
    return inst


ok = err = 0
with ThreadPoolExecutor(max_workers=8) as ex:
    futs = [ex.submit(one, i) for i in insts]
    for i, fu in enumerate(as_completed(futs), 1):
        try:
            fu.result()
            ok += 1
        except Exception as e:
            err += 1
            if err <= 8:
                print("err", e, flush=True)
        if i % 50 == 0:
            print(i, "ok", ok, "err", err, flush=True)
print("done ok", ok, "err", err, flush=True)
import json

rows = json.loads((cdir / "IRYS_USDT_SWAP_1H.json").read_text(encoding="utf-8"))
print(
    "IRYS tip",
    datetime.fromtimestamp(int(rows[-1][0]) / 1000, BJ),
    "n",
    len(rows),
    flush=True,
)
