#!/usr/bin/env python3
from __future__ import annotations

import gc
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
import retest_live_8slot_hold18_last1y as h18
import retest_live_onboard_offboard as ob
from bt_intrabar import IntraBarResolver

BJ = timezone(timedelta(hours=8))


def main() -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    day = "2026-09-02"
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    t_lo = int(d.timestamp() * 1000)
    t_hi = t_lo + 86_400_000
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t_lo - 2 * bt.DAY_MS, t_hi)
    stamps = [t for t in ob._all_hour_stamps(maps) if t_lo <= t < t_hi]
    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - bt.DAY_MS, http_workers=1)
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
        entry_block_last_sec=480,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=1300,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
    )
    trades = r.get("trades") or []
    print(
        f"n={len(trades)} tp={r.get('n_tp')} sl={r.get('n_sl')} pnl={r.get('pnl')}",
        flush=True,
    )
    want = ("ZORA", "0G", "TRUMP", "SOXL", "MSTR", "ZEC", "ENA", "NEAR", "KORU")
    for t in trades:
        if not any(w in t["inst"] for w in want):
            continue
        et = datetime.fromtimestamp(t["entry_ts"] / 1000, BJ)
        xt = datetime.fromtimestamp(t["exit_ts"] / 1000, BJ)
        print(
            f"{t['inst']:18} {t['reason']:4} "
            f"in={et:%H:%M} out={xt:%H:%M} hold={t.get('hold_h')} "
            f"px_ret={t.get('px_ret')} entry_px={t.get('entry_px')} pnl={t.get('pnl')}",
            flush=True,
        )
    out = ROOT / "runs" / "bt_flows" / "F_sl10_20260902_eq1300_trades.json"
    out.write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
