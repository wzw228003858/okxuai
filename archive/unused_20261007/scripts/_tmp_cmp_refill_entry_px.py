#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

rows = list(
    csv.DictReader(
        (ROOT / "runs/bt_flows/F_A_oldpath_jan24_trades_replay.csv").open(
            encoding="utf-8-sig"
        )
    )
)
rows.sort(key=lambda r: int(r["entry_ts"]))

print(
    f"{'entry_bj':19} {'inst':22} {'entry_px':>14} {'1H_open':>14} {'bps':>8}  note"
)
cache: dict[str, list] = {}
for r in rows:
    ts = int(r["entry_ts"])
    hour = (ts // 3_600_000) * 3_600_000
    inst = r["inst"]
    ep = float(r["entry_px"])
    if inst not in cache:
        cache[inst] = load_stored_candles(inst, "1H") or []
    o = None
    for b in cache[inst]:
        if int(float(b[0])) == hour:
            o = float(b[1])
            break
    note = "hour_open(=1H)" if ts == hour else "MID→1s"
    if o is None:
        print(f"{r['entry_bj']:19} {inst:22} {ep:14.8g} {'?':>14} {'?':>8}  {note}")
        continue
    bps = (ep / o - 1.0) * 10_000
    print(f"{r['entry_bj']:19} {inst:22} {ep:14.8g} {o:14.8g} {bps:+8.2f}  {note}")
