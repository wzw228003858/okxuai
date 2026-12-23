# -*- coding: utf-8 -*-
"""D 现基线：2026-10-20 00:00–02:00 BJ，看 0 点与 1 点开仓。空仓起步，种子 500 复利。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
from _bt_probe_bj01_fade3_exit_monthly_jan25_sep26 import _ov  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"


def _refresh_1h_tips() -> None:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from okxuai.history import ensure_candles

    files = sorted((ROOT / "data" / "candles").glob("*_USDT_SWAP_1H.json"))
    insts = [p.name[: -len("_1H.json")].replace("_", "-") for p in files]
    print(f"refresh 1H tips n={len(insts)}", flush=True)
    ok = 0

    def _one(inst: str) -> str:
        ensure_candles(inst, "1H", limit=8, tip_limit=8, refresh_tip=True)
        return inst

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_one, inst) for inst in insts]
        for i, fut in enumerate(as_completed(futs), 1):
            fut.result()
            ok += 1
            if i % 80 == 0 or i == len(futs):
                print(f"  tip {i}/{len(futs)}", flush=True)
    print(f"refresh 1H tips done {ok}", flush=True)


def main() -> None:
    os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
    os.environ.pop("OKXUAI_BT_SKIP_UNIVERSE_SYNC", None)
    _refresh_1h_tips()
    t0 = ovn._ms("2026-10-20")
    last = t0 + ovn.bt.HOUR_MS  # 01:00 stamp included
    ovn._init(t0, last)
    stamps = [t for t in ovn._WORKER["stamps_all"] if t0 <= t <= last]
    assert stamps, "no stamps"
    ov = _ov()
    ov["keep_trades"] = True
    ov["eod_flat"] = False
    ov["stop_at_min_eq"] = False
    ov_clean = {
        k: v
        for k, v in ov.items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    bar_ms = int(ov_clean.get("majors_maps_bar_ms") or 60_000)
    majors_maps = {"BTC-USDT-SWAP": {}, "ETH-USDT-SWAP": {}, "SOL-USDT-SWAP": {}}
    soft = float(ov_clean.get("day_flow_btc_thr") or 0.01)
    sl_v = 0.10
    kw = dict(
        maps=ovn._WORKER["maps"],
        stamps=stamps,
        deny=set(),
        cool=ovn.a6.PAST5_COOL_OFF,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + ovn.bt.HOUR_MS,
        tp=ovn.a6.NO_FIXED_TP_PCT,
        sl=sl_v,
        lever=float(ovn.LEVER),
        max_slots=6,
        max_hold_h=ovn.a6.MAX_HOLD_DISABLED_H,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ovn._WORKER["intrabar"],
        eq0=ovn.EQ0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=0.10,
        stop_at_min_eq=False,
        eod_flat=False,
        exit_slip=float(ovn.a6.SLIP),
        sl_book_margin=float(sl_v) * float(ovn.LEVER),
        allow_mid_refill=True,
        flat_loss_bj_open=True,
        div_exit_thr=0.015,
        div_entry_thr=0.015,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=majors_maps,
        majors_maps_bar_ms=bar_ms,
        daily_path=str(FLOW / "F_overnight_D_open_20261020_h01_daily.csv"),
        daily_print_tag="D/h01",
        keep_trades=True,
    )
    kw.update(ov_clean)
    if "min_abs_ret" in kw:
        ovn.bt.GATES["min_abs_ret"] = float(kw.pop("min_abs_ret"))
    if "max_abs_ret" in kw:
        ovn.bt.GATES["max_abs_ret"] = float(kw.pop("max_abs_ret"))
    r = a6.simulate_6slot(**kw)
    trades = list(r.get("trades") or [])
    out = FLOW / "F_trades_D_open_20261020_h01.json"
    out.write_text(json.dumps(trades, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"TRADES {out} n={len(trades)} n_enter={r.get('n_enter')} eq={r.get('equity_end')}", flush=True)
    for t in trades:
        print(
            f"{t.get('entry_bj')} {t.get('side')} {t.get('inst')} "
            f"px={t.get('entry_px')} rr={t.get('rank_ret')} "
            f"exit={t.get('exit_bj')} {t.get('reason')} pnl={t.get('pnl')}",
            flush=True,
        )
    skips = {k: v for k, v in r.items() if str(k).startswith("n_skip") and v}
    print("SKIPS", json.dumps(skips, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
