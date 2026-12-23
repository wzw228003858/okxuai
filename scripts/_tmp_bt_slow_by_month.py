# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

LOG = Path(
    r"C:\Users\Administrator\.cursor\projects\d-okxuai\terminals\361838.txt"
)

hour_re = re.compile(r"hour=(202[56]-\d{2})-\d{2}")
ok_re = re.compile(r"\[intrabar\] day OK \S+ \S+ .*?\(([0-9.]+)s\)")
empty_re = re.compile(r"\[intrabar\] day empty")
drop_re = re.compile(r"\[intrabar\] drop")
fat_re = re.compile(r"\[FAT\]")
daily_re = re.compile(
    r"\[A_bj01_sm_slv06/oct25sep26\] (202[56]-\d{2}-\d{2}) mtm="
)


def main() -> None:
    by: dict[str, dict] = defaultdict(
        lambda: {
            "hours": 0,
            "ok": 0,
            "ok_sec": 0.0,
            "empty": 0,
            "drop": 0,
            "fat": 0,
            "days": 0,
        }
    )
    cur_m = None
    for line in LOG.open(encoding="utf-8", errors="ignore"):
        m = hour_re.search(line)
        if m:
            cur_m = m.group(1)
            by[cur_m]["hours"] += 1
        dm = daily_re.search(line)
        if dm:
            cur_m = dm.group(1)[:7]
            by[cur_m]["days"] += 1
        if not cur_m:
            continue
        mo = ok_re.search(line)
        if mo:
            by[cur_m]["ok"] += 1
            by[cur_m]["ok_sec"] += float(mo.group(1))
        if empty_re.search(line):
            by[cur_m]["empty"] += 1
        if drop_re.search(line):
            by[cur_m]["drop"] += 1
        if fat_re.search(line):
            by[cur_m]["fat"] += 1

    print(
        f"{'month':>8} {'hours':>6} {'ok':>5} {'ok_s':>8} "
        f"{'empty':>6} {'drop':>6} {'fat':>5}"
    )
    for k in sorted(by):
        d = by[k]
        print(
            f"{k:>8} {d['hours']:6d} {d['ok']:5d} {d['ok_sec']:8.0f} "
            f"{d['empty']:6d} {d['drop']:6d} {d['fat']:5d}"
        )


if __name__ == "__main__":
    main()
