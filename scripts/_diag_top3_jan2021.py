#!/usr/bin/env python3
"""Diagnose why certain days had zero entries (top3-all-abs gate)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402

BJ = timezone(timedelta(hours=8))


def hour_ts(day_str: str, h: int) -> int:
    y, m, d = map(int, day_str.split("-"))
    ts = int(datetime(y, m, d, h, tzinfo=BJ).timestamp() * 1000)
    return (ts // bt.HOUR_MS) * bt.HOUR_MS


def analyze_day(maps, vol_idx, day_str: str) -> None:
    fail_top3 = fail_disp = pass_h = 0
    best_fail = None
    sample_fail = None
    for h in range(24):
        ht = hour_ts(day_str, h)
        board = bt.board_open24(maps, ht, vol_idx=vol_idx)
        rets = board.get("rets") or {}
        if len(rets) < 8:
            continue
        vals = list(rets.values())
        if max(vals) - min(vals) < bt.GATES["min_disp"]:
            fail_disp += 1
            continue
        ordered = sorted(rets.items(), key=lambda x: x[1])
        top3 = ordered[:3]
        if len(top3) < 3 or any(float(r) > -0.10 for _, r in top3):
            fail_top3 += 1
            worst = max(float(r) * 100 for _, r in top3)
            if best_fail is None or worst > best_fail[0]:
                best_fail = (worst, h, [(i, round(r * 100, 1)) for i, r in top3])
            if sample_fail is None:
                sample_fail = (h, [(i, round(r * 100, 1)) for i, r in top3])
        else:
            pass_h += 1
    print(
        f"{day_str}: pass={pass_h}/24 disp_fail={fail_disp} top3_fail={fail_top3}",
        flush=True,
    )
    if best_fail:
        print(f"  closest top3 (worst of top3 least negative): h={best_fail[1]:02d} {best_fail[2]}", flush=True)
    if sample_fail and pass_h == 0:
        print(f"  sample h={sample_fail[0]:02d} top3={sample_fail[1]}", flush=True)


def main() -> int:
    bt.GATES["min_abs_ret"] = 0.10
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    vol_idx = bt.build_vol_prefix(maps)
    for day in [
        "2021-01-06",
        "2021-01-07",
        "2021-01-08",
        "2021-01-09",
        "2021-01-10",
        "2021-01-11",
        "2021-01-12",
        "2021-01-13",
    ]:
        analyze_day(maps, vol_idx, day)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
