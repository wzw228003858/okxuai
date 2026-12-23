# -*- coding: utf-8 -*-
"""Exact recon _bt_book kwargs vs full C — ZRO@06."""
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

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
from bt_intrabar import IntraBarResolver

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000


def bj(ts: int) -> str:
    return datetime.fromtimestamp(int(ts) / 1000, BJ).strftime("%H:%M")


def run(tag: str, kw: dict) -> None:
    r = a6.simulate_6slot(**kw)
    opens = [
        f"{str(L.get('inst')).split('-')[0]}:{L.get('side')}@{bj(L.get('entry_ts'))}"
        for L in (r.get("open_legs_end") or [])
    ]
    zro = [o for o in opens if o.startswith("ZRO")]
    print(
        f"{tag}: enter={r.get('n_enter')} open={opens} "
        f"zro={zro or 'NO'} tight={r.get('n_skip_regime_tight')} "
        f"div_e={r.get('n_skip_div_entry')}"
    )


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
    # recon snapshot ~06:17
    t1 = int(datetime(2026, 9, 24, 6, 17, tzinfo=BJ).timestamp() * 1000)
    hour_ts = (t1 // HOUR_MS) * HOUR_MS
    stamps = list(range(t0, hour_ts + 1, HOUR_MS))
    print(f"stamps={[datetime.fromtimestamp(s/1000,BJ).strftime('%H') for s in stamps]}")

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel

    soft = float(lc.get("day_flow_btc_thr") or 0.003)
    base = dict(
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
        eq0=500.0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.015,
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_reclaim_day_open=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=soft,
        trail_arm=0.07,
        trail_gap=0.015,
        trail_cool_h=4.0,
        board_displace_filter=True,
        stop_at_min_eq=False,
        eod_flat=False,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.5,
        allow_mid_refill=True,
        keep_trades=True,
    )

    ib1 = IntraBarResolver(offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=2)
    # Exact recon _bt_book (missing divx/mff/flat_loss/green/red_thr; flip_long forced False)
    run(
        "recon_exact",
        {
            **base,
            "intrabar": ib1,
            "consec_sl_cap": 0,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "skip_major_mode": "btc",
            "major_up_sticky_day": True,
            "major_up_flip_long": False,
            "majors_ref": "both",
            "hedge_flip_free_slots": 4,
            "day_pnl_regime": True,
            "day_regime_anchor": "majors_align",
            "day_regime_tight_block_entry": True,
            "short_sl_board_cool_bj_day": True,
            "flat_all_bj_open": False,
        },
    )

    ib2 = IntraBarResolver(offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=2)
    run(
        "full_C",
        {
            **base,
            "intrabar": ib2,
            "consec_sl_cap": 0,
            "skip_major_mode": "either",
            "major_up_flip_long": True,
            "majors_ref": "both",
            "hedge_flip_free_slots": 4,
            "day_pnl_regime": True,
            "day_regime_anchor": "majors_align",
            "day_regime_tight_block_entry": True,
            "day_regime_red_thr": soft,
            "day_regime_recover_thr": 0.0015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_only_if_flow_long": True,
            "major_flat_short_cool_h": 2.0,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.015,
            "div_exit_thr": 0.02,
            "div_entry_thr": 0.02,
            "div_entry_max_lead": 0.05,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 1800.0,
            "div_cool_h": 1.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
