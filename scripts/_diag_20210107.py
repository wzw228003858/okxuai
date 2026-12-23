#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose why 2021-01-07 had no entries."""
from __future__ import annotations

import gc
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> int:
    t0 = int(datetime(2021, 1, 1, tzinfo=BJ).timestamp() * 1000)
    t1 = int(datetime(2021, 1, 12, tzinfo=BJ).timestamp() * 1000)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - bt.DAY_MS, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t < t1]
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = False
    bt.GATES["min_abs_ret"] = 0.10
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=500,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
    )
    trades = r.get("trades") or []
    print(
        f"n_trades={len(trades)} n_skip_consec={r.get('n_skip_consec')} "
        f"n_consec_flat={r.get('n_consec_flat')} n_day_melt={r.get('n_day_melt')}",
        flush=True,
    )
    print("--- exits Jan 4–9 ---", flush=True)
    for t in trades:
        day = str(t.get("day") or "")
        if not (day.startswith("2021-01-0") and day <= "2021-01-09"):
            continue
        if day < "2021-01-04":
            continue
        et = datetime.fromtimestamp(int(t["exit_ts"]) / 1000, BJ)
        en = datetime.fromtimestamp(int(t["entry_ts"]) / 1000, BJ)
        print(
            f"{day} exit={et:%m-%d %H:%M} reason={t['reason']:12} "
            f"inst={str(t['inst'])[:20]:20} pnl={float(t['pnl']):+.2f} "
            f"hold={float(t['hold_h']):.2f}h entry={en:%m-%d %H:%M}",
            flush=True,
        )
    # streak reconstruction
    print("--- consec streak (exit order) ---", flush=True)
    streak = 0
    for t in sorted(trades, key=lambda x: int(x["exit_ts"])):
        day = str(t.get("day") or "")
        if day > "2021-01-09":
            break
        reason = str(t.get("reason") or "")
        et = datetime.fromtimestamp(int(t["exit_ts"]) / 1000, BJ)
        if reason == "tp":
            streak = 0
        elif reason in ("sl", "liq"):
            streak += 1
        print(
            f"{et:%m-%d %H:%M} {reason:12} streak→{streak} "
            f"{'(CONSEC COOL+FLAT)' if streak >= 3 and reason in ('sl','liq') else ''}",
            flush=True,
        )
        if streak >= 3 and reason in ("sl", "liq"):
            streak = 0  # engine resets after trigger
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
