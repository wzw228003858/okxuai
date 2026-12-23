# -*- coding: utf-8 -*-
"""Why didn't independent BT open ZRO at 06 on 2026-09-24?"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = "100"

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
import retest_live_onboard_offboard as ob
from bt_intrabar import IntraBarResolver

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000


def main() -> int:
    rec = json.loads(
        (ROOT / "runs" / "recommend_F_C_t03_a7g15.json").read_text(encoding="utf-8")
    )
    lc = rec.get("live_cfg") or {}
    gates = rec.get("gates") or {}
    bt.TOP_N = 5
    bt.GATES = dict(bt.GATES)
    bt.GATES.update(
        min_abs_ret=float(gates.get("min_abs_ret") or 0.05),
        max_abs_ret=float(gates.get("max_abs_ret") or 0.30),
        min_vol=float(gates.get("min_vol") or 20e6),
        min_disp=float(gates.get("min_disp") or 0.08),
    )

    day0 = datetime(2026, 9, 24, 0, 0, tzinfo=BJ)
    t0 = int(day0.timestamp() * 1000)
    # simulate to 06:30 like live ZRO fill ~06:03
    t1 = int(datetime(2026, 9, 24, 6, 30, tzinfo=BJ).timestamp() * 1000)
    hour_ts = (t1 // HOUR_MS) * HOUR_MS
    stamps = list(range(t0, hour_ts + 1, HOUR_MS))

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    ib = IntraBarResolver(offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=2)

    soft = float(lc.get("day_flow_btc_thr") or rec.get("day_flow_btc_thr") or 0.003)
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.0,
        sl=0.10,
        lever=5.0,
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=500.0,
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.015,
        skip_major_mode="btc",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=soft,
        hedge_flip_free_slots=4,
        trail_arm=0.07,
        trail_gap=0.015,
        trail_cool_h=4.0,
        board_displace_filter=True,
        stop_at_min_eq=False,
        eod_flat=False,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.5,
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.05,
        day_green_trail_gap=0.015,
        day_regime_red_thr=soft,
        day_regime_recover_thr=0.0015,
        majors_ref="both",
        major_flat_only_if_flow_long=True,
        keep_trades=True,
    )
    # also match recon's thinner kwargs for contrast
    print("RUN full C stack keep_trades → 06:30", flush=True)
    r = a6.simulate_6slot(**kw)
    trades = r.get("trades") or []
    open_end = r.get("open_legs_end") or []

    def bj(ts):
        return datetime.fromtimestamp(ts / 1000, BJ).strftime("%Y-%m-%d %H:%M")

    print(f"eq={r.get('equity_end')} n_enter={r.get('n_enter')} open_end={len(open_end)}")
    skips = {k: r.get(k) for k in sorted(r) if str(k).startswith("n_skip")}
    print("skips", {k: v for k, v in skips.items() if v})
    print("\n## entries")
    for tr in trades:
        ets = int(tr.get("entry_ts") or 0)
        print(
            f"  {bj(ets)} {tr.get('side')} {str(tr.get('inst')).split('-')[0]} "
            f"rr={tr.get('rank_ret')} reason_exit={tr.get('reason')}"
        )
    print("\n## open_end")
    for L in open_end:
        print(
            f"  {L.get('side')} {str(L.get('inst')).split('-')[0]} "
            f"entry={bj(int(L.get('entry_ts') or 0))} rr={L.get('rank_ret')}"
        )

    # panel open24 at 06:00 for ZRO/LIT/RAY
    h6 = int(datetime(2026, 9, 24, 6, 0, tzinfo=BJ).timestamp() * 1000)
    print("\n## panel open24 @06:00 (BT maps)")
    for inst in ["RAY-USDT-SWAP", "LIT-USDT-SWAP", "ZRO-USDT-SWAP"]:
        row = (maps.get(inst) or {}).get(h6)
        row24 = (maps.get(inst) or {}).get(h6 - 24 * HOUR_MS)
        if not row or not row24:
            print(f"  {inst.split('-')[0]} missing bar")
            continue
        o = float(row[1])
        o24 = float(row24[1])
        rr = o / o24 - 1.0 if o24 > 0 else None
        print(
            f"  {inst.split('-')[0]} open={o} open24={o24} rr={rr:+.4%} "
            f"pass5%={abs(rr) >= 0.05 if rr is not None else None}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
