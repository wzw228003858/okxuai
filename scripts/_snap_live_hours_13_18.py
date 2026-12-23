# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from _hour_freeze_entry_cmp import _cmp, _line  # noqa: E402

LOG = ROOT / "runs" / "live_board_D.log"
DAY = "2026-10-09"
HOURS = list(range(13, 19))


def main() -> None:
    want = {f"{h:02d}" for h in HOURS}
    by = {
        f"{DAY}T{hh:02d}": {
            "sim": [],
            "t59": None,
            "h00_send": None,
            "h00_win": None,
            "freeze_disk": None,
            "thin": None,
            "wave": None,
            "entry_plan": None,
            "blag": [],
            "fire": None,
        }
        for hh in HOURS
    }
    with LOG.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.startswith(f"{DAY} 1"):
                continue
            hh = line[11:13]
            if hh not in want:
                continue
            key = f"{DAY}T{hh}"
            d = by[key]
            body = line.split("INFO] ", 1)[-1].strip() if "INFO]" in line else line.strip()
            if "BOARD t59" in line and d["t59"] is None:
                d["t59"] = f"{line[:19]} {body[:110]}"
            if "BOARD h00 send" in line and d["h00_send"] is None:
                d["h00_send"] = f"{line[:19]} {body[:110]}"
            if "BOARD h00 win" in line:
                d["h00_win"] = f"{line[:19]} {body[:130]}"
            if "BOARD FREEZE disk save" in line and f"hour={key}" in line and not d["freeze_disk"]:
                d["freeze_disk"] = line[:19]
            if "bj01 skip_mild_thin" in line:
                d["thin"] = body[:150]
            if "bj01 wave side=" in line:
                d["wave"] = body[:200]
            if "shared entry plan" in line:
                d["entry_plan"] = body[:180]
            if "btc_lag" in line and "skip " in line:
                d["blag"].append(body[:150])
            if "shared fire account=D_wzwzh" in line and not d["fire"]:
                d["fire"] = line[:19]
            if "SIM ORDER" in line and int(line[14:16]) < 8:
                d["sim"].append(body)

    for hh in HOURS:
        key = f"{DAY}T{hh:02d}"
        d = by[key]
        print("=" * 56)
        print(f"HOUR {key}")
        print(f"  h00_send {d['h00_send'] or '-'}")
        print(f"  h00_win  {d['h00_win'] or '-'}")
        print(f"  t59      {d['t59'] or '-'}")
        print(f"  fire/首批 {d['fire'] or '-'}")
        print(f"  落盘     {d['freeze_disk'] or '-'}")
        print(f"  thin     {d['thin'] or '-'}")
        print(f"  wave     {d['wave'] or '-'}")
        print(f"  plan     {d['entry_plan'] or '-'}")
        for b in d["blag"][:8]:
            print(f"  blag     {b}")
        acc: dict[str, list[str]] = defaultdict(list)
        for s in d["sim"]:
            m = re.search(r"account=(\S+)", s)
            a = m.group(1) if m else "?"
            m2 = re.search(r"side=(\w+) inst=([\w-]+) sz=([0-9.]+) last=([0-9.]+)", s)
            if m2:
                acc[a].append(
                    f"{m2.group(1)} {m2.group(2).split('-')[0]} sz={m2.group(3)} @{m2.group(4)}"
                )
        for a, legs in sorted(acc.items()):
            print(f"  {a}: {' | '.join(legs)}")
        if not d["sim"]:
            print("  模拟单 无")
        row = _cmp(datetime(2026, 10, 9, hh, 0, 0, tzinfo=BJ))
        print(_line(row))
        # shared plan coins from sim of any account
        coins = []
        if acc:
            first = next(iter(acc.values()))
            coins = [x.split()[0] + ":" + x.split()[1] for x in first]
        print(f"  共享名单摘要 {' '.join(coins) if coins else '无'}")


if __name__ == "__main__":
    main()
