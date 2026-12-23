# -*- coding: utf-8 -*-
"""Compare recon-thin vs full-C kwargs for ZRO@06."""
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


def run(tag: str, kw_extra: dict) -> None:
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
    t1 = int(datetime(2026, 9, 24, 6, 30, tzinfo=BJ).timestamp() * 1000)
    hour_ts = (t1 // HOUR_MS) * HOUR_MS
    stamps = list(range(t0, hour_ts + 1, HOUR_MS))
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    ib = IntraBarResolver(offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=2)
    soft = float(lc.get("day_flow_btc_thr") or 0.003)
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
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.015,
        skip_major_mode="btc",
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
    kw.update(kw_extra)
    r = a6.simulate_6slot(**kw)

    def bj(ts):
        return datetime.fromtimestamp(int(ts) / 1000, BJ).strftime("%H:%M")

    opens = []
    for L in r.get("open_legs_end") or []:
        opens.append(
            f"{str(L.get('inst')).split('-')[0]}@{bj(L.get('entry_ts'))}"
        )
    # also from trades still open - open_legs_end is enough
    print(
        f"{tag}: enter={r.get('n_enter')} open={opens} "
        f"skip_tight={r.get('n_skip_regime_tight')} "
        f"skip_div={r.get('n_skip_div_entry')}"
    )


def main() -> int:
    # A) recon-like (from _bt_book hardcoded bits)
    run(
        "recon_thin",
        {
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_up_flip_long": False,
            "major_up_sticky_day": True,
            "skip_major_mode": "btc",
            "majors_ref": "btc",
            "hedge_flip_free_slots": 0,
            "day_pnl_regime": True,
            "day_regime_anchor": "majors_align",
            "day_regime_tight_block_entry": True,
            "short_sl_board_cool_bj_day": True,
            "flat_all_bj_open": False,
            # NO divx, NO mff, NO flat_loss, NO green trail, majors_ref=btc
        },
    )
    # B) recon + majors both + flip free (still no divx)
    run(
        "recon+both",
        {
            "consec_sl_cap": 0,
            "major_up_flip_long": True,
            "majors_ref": "both",
            "hedge_flip_free_slots": 4,
            "day_pnl_regime": True,
            "day_regime_tight_block_entry": True,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_only_if_flow_long": True,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.015,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        },
    )
    # C) + divx (live C)
    run(
        "full_C_divx",
        {
            "consec_sl_cap": 0,
            "major_up_flip_long": True,
            "majors_ref": "both",
            "hedge_flip_free_slots": 4,
            "day_pnl_regime": True,
            "day_regime_tight_block_entry": True,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_only_if_flow_long": True,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.015,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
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
