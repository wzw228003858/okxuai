# -*- coding: utf-8 -*-
"""Print live+BT reconcile for hours 0-1 (BJ)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

from _hour_freeze_entry_cmp import _bt_print, _cmp, _line  # noqa: E402

LOG = ROOT / "runs" / "live_board_D.log"
DAY = os.environ.get("RECON_DAY", "2026-10-10")
HOURS = [0, 1]


def _parse_live() -> dict[str, dict]:
    want = {f"{h:02d}" for h in HOURS}
    by: dict[str, dict] = {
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
    # pre-hour thin/wave often logged at HH-1:59
    pre_lines: dict[str, list] = {f"{DAY}T{hh:02d}": [] for hh in HOURS}
    with LOG.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.startswith(DAY + " "):
                continue
            hh = line[11:13]
            mm = int(line[14:16])
            # attach :59 prep to next hour
            if mm >= 59 and hh in want:
                next_h = (int(hh) + 1) % 24
                if next_h in HOURS or (hh == "00" and 1 in HOURS):
                    nk = f"{DAY}T{next_h:02d}"
                    if nk in by and ("bj01" in line or "btc_lag" in line):
                        pre_lines[nk].append(line)
            if hh not in want:
                continue
            key = f"{DAY}T{hh}"
            d = by[key]
            body = line.split("INFO] ", 1)[-1].strip() if "INFO]" in line else line.strip()
            if "BOARD t59" in line and d["t59"] is None:
                d["t59"] = line[:19] + " " + body[:100]
            if "BOARD h00 send" in line and d["h00_send"] is None:
                d["h00_send"] = line[:19] + " " + body[:100]
            if "BOARD h00 win" in line:
                d["h00_win"] = line[:19] + " " + body[:120]
            if "BOARD FREEZE disk save" in line and f"hour={key}" in line and d["freeze_disk"] is None:
                d["freeze_disk"] = line[:19]
            if "bj01 skip_mild_thin" in line:
                d["thin"] = body[:140]
            if "bj01 wave side=" in line:
                d["wave"] = body[:180]
            if "shared entry plan" in line:
                d["entry_plan"] = body[:160]
            if "btc_lag" in line and "skip " in line:
                d["blag"].append(body[:140])
            if "shared fire account=D_wzwzh" in line and d["fire"] is None:
                d["fire"] = line[:19]
            if "SIM ORDER" in line and mm < 8:
                d["sim"].append(body)
    # apply pre-hour wave/thin if missing
    for key, lines in pre_lines.items():
        d = by[key]
        for line in lines:
            body = line.split("INFO] ", 1)[-1].strip() if "INFO]" in line else line.strip()
            if "bj01 skip_mild_thin" in line and not d["thin"]:
                d["thin"] = body[:140]
            if "bj01 wave side=" in line and not d["wave"]:
                d["wave"] = body[:180]
            if "btc_lag" in line and "skip " in line:
                d["blag"].append(body[:140])
    return by


def _group_sim(sims: list[str]) -> dict[str, list[str]]:
    acc: dict[str, list[str]] = defaultdict(list)
    for s in sims:
        m = re.search(r"account=(\S+)", s)
        a = m.group(1) if m else "?"
        m2 = re.search(
            r"side=(\w+) inst=([\w-]+) sz=([0-9.]+) last=([0-9.]+)", s
        )
        if m2:
            coin = m2.group(2).split("-")[0]
            acc[a].append(f"{m2.group(1)} {coin} sz={m2.group(3)} @{m2.group(4)}")
        else:
            acc[a].append(s[:100])
    return dict(sorted(acc.items()))


def _run_bt(hour_key: str, eq: str = "170.0") -> str:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "_bt_hour_as_open0.py"), hour_key, eq],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={
            **dict(**{k: v for k, v in os.environ.items()}),
            "BT_SKIP_UNIVERSE_SYNC": "1",
            "PYTHONPATH": f"{ROOT / 'src'};{ROOT / 'scripts'}",
        },
    )
    return (proc.stdout or "") + (proc.stderr or "")


def main() -> None:
    y, m, d = [int(x) for x in DAY.split("-")]
    live = _parse_live()
    for hh in HOURS:
        key = f"{DAY}T{hh:02d}"
        hour = datetime(y, m, d, hh, 0, 0, tzinfo=BJ)
        print("=" * 60, flush=True)
        dd = live[key]
        print(f"HOUR {key} 实盘", flush=True)
        print(f"  h00_send {dd['h00_send'] or '-'}", flush=True)
        print(f"  h00_win  {dd['h00_win'] or '-'}", flush=True)
        print(f"  fire     {dd['fire'] or '-'}", flush=True)
        print(f"  落盘     {dd['freeze_disk'] or '-'}", flush=True)
        print(f"  thin     {dd['thin'] or '-'}", flush=True)
        print(f"  wave     {dd['wave'] or '-'}", flush=True)
        print(f"  plan     {dd['entry_plan'] or '-'}", flush=True)
        for b in dd["blag"][:6]:
            print(f"  blag     {b}", flush=True)
        for a, legs in _group_sim(dd["sim"]).items():
            print(f"  {a}: {' | '.join(legs)}", flush=True)
        if not dd["sim"]:
            print("  模拟单 无", flush=True)

        row = _cmp(hour)
        print(_line(row), flush=True)

        print(f"... BT {key} ...", flush=True)
        bt_text = _run_bt(key)
        keep = []
        for line in bt_text.splitlines():
            s = line.strip()
            if (
                s.startswith("long ")
                or s.startswith("short ")
                or "PICK" in s
                or "n_enter" in s
                or s.startswith("eq")
                or "equity" in s.lower()
                or "FAIL" in s
                or "Error" in s
                or "Traceback" in s
            ):
                keep.append(line)
        print("\n".join(keep[-40:] if keep else bt_text[-2500:]), flush=True)
        print(_bt_print(row, bt_text), flush=True)


if __name__ == "__main__":
    main()
