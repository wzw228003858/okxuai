#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y live pack melt17% block — dump every leg to jsonl for loss analysis."""
from __future__ import annotations

import gc
import json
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
EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
TRADES = FLOW / f"live_melt17_block_last1y_eq{int(EQ0)}_trades.jsonl"
OUT = FLOW / f"live_melt17_block_last1y_eq{int(EQ0)}_trades_meta.json"


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = False
    bt.GATES["min_abs_ret"] = 0.10
    rng = (
        f"{datetime.fromtimestamp(t0/1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last/1000, BJ):%Y-%m-%d}"
    )
    print(f"last1y keep_trades range={rng}", flush=True)
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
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
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
    )
    trades = r.get("trades") or []
    FLOW.mkdir(parents=True, exist_ok=True)
    with TRADES.open("w", encoding="utf-8") as f:
        for t in trades:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    meta = {
        "range": rng,
        "n_trades": len(trades),
        "pnl": r.get("pnl"),
        "dd": r.get("dd"),
        "equity_end": r.get("equity_end"),
        "trades_path": str(TRADES),
    }
    OUT.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {TRADES} n={len(trades)} pnl={r.get('pnl')} dd={r.get('dd')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
