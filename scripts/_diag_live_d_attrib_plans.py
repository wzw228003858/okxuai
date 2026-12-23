#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

DAY = datetime.now(tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
LOG = Path(__file__).resolve().parents[1] / "runs" / "live_board_D.log"
ACCS = ["D_czd", "D_dl", "D_ry", "D_wl", "D_wzwzh"]


def main() -> int:
    tick = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] tick book=D account=(?P<a>D_\w+) "
        r"action=(?P<act>\S+) open=(?P<o>\d+) eq=(?P<eq>[0-9.]+)"
    )
    size = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] size plan session=(?P<sess>{DAY}_h\d+)"
        r".*eq=(?P<eq>[0-9.]+) sleeve=(?P<sleeve>[0-9.]+) free=(?P<free>[0-9.]+) "
        r"locked=(?P<locked>[0-9.]+).*pending=(?P<p>\d+) held=(?P<held>\[[^\]]*\]) "
        r"margins=(?P<m>\{{.*\}})"
    )
    eq_series: dict[str, list] = defaultdict(list)
    sizes: list[dict] = []
    with LOG.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line.startswith(DAY):
                continue
            if "bj01 long flat before 01:00" in line:
                print("SKIP_H1", line[:200])
            m = tick.match(line.rstrip())
            if m:
                eq_series[m.group("a")].append(
                    (m.group("ts"), m.group("act"), int(m.group("o")), float(m.group("eq")))
                )
                continue
            m = size.match(line.rstrip())
            if m:
                sizes.append(m.groupdict())

    print("size plans -> account:")
    for s in sizes:
        pe = float(s["eq"])
        best = None
        bd = 1e9
        for a in ACCS:
            for _ts, _act, _o, eq in eq_series[a]:
                d = abs(eq - pe)
                if d < bd:
                    bd = d
                    best = a
        tag = best if bd < 1.0 else "UNMATCHED"
        print(
            f"  {s['ts']} {s['sess']} -> {tag} dd={bd:.3f} "
            f"pending={s['p']} held={s['held']} margins={s['m']}"
        )

    print("\nwzwzh equity path (open change / big move / wait_funds):")
    prev = None
    for ts, act, o, eq in eq_series["D_wzwzh"]:
        if (
            prev is None
            or o != prev[2]
            or abs(eq - prev[3]) > 30
            or act in ("wait_funds", "entered", "enter_fail")
        ):
            print(f"  {ts} {act} open={o} eq={eq:.2f}")
        prev = (ts, act, o, eq)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
