#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""keep_trades drill for jun26 a5g05_cs2_mfb10 — exit reasons on killer days."""
from __future__ import annotations

import gc
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = "100"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
soft = 0.01


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def main() -> None:
    rec = json.loads((ROOT / "runs/recommend_F_flip05_trail.json").read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))

    keep = _ms("2026-06-01")
    last = _ms("2026-07-01") - bt.HOUR_MS
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep <= t <= last]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep, http_workers=2)
    sl_v = 0.10
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=float(bt.LEVER),
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=2,
        consec_sl_cool_h=1.0,
        consec_sl_flat=True,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_min_btc=0.01,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.05,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(stack.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(bt.LEVER),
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
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        keep_trades=True,
    )
    r = a6.simulate_6slot(**kw)
    trades = list(r.get("trades") or [])
    print(f"eq_end={r.get('equity_end'):.1f} trades={len(trades)} long={r.get('n_enter_long')}")

    # overall reason pnl
    by_reason: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        reason = str(t.get("reason") or t.get("exit_reason") or "?")
        pnl = float(t.get("pnl") or t.get("pnl_u") or 0.0)
        side = str(t.get("side") or "")
        by_reason[f"{side}/{reason}"].append(pnl)
    print("\n=== exit reason pnl sum (all month) ===")
    rows = sorted(
        ((k, sum(v), len(v), sum(1 for x in v if x > 0) / max(1, len(v))) for k, v in by_reason.items()),
        key=lambda x: x[1],
    )
    for k, s, n, wr in rows:
        print(f"  {k:<28} n={n:3d} sum={s:+8.1f} wr={wr:.0%}")

    focus = {"2026-06-03", "2026-06-06", "2026-06-25"}
    print("\n=== killer days by reason ===")
    for day in sorted(focus):
        day_tr = [t for t in trades if str(t.get("exit_day") or t.get("day") or "").startswith(day[:10]) or str(t.get("exit_ts") or "").startswith(day)]
        # try exit date fields
        day_tr = []
        for t in trades:
            ed = str(t.get("exit_day") or t.get("day_exit") or t.get("day") or "")
            if not ed:
                # from exit_ts
                ets = t.get("exit_ts") or t.get("t_exit") or t.get("hit_ts")
                if ets:
                    ed = datetime.fromtimestamp(int(ets) / 1000, tz=BJ).strftime("%Y-%m-%d")
            if ed.startswith(day):
                day_tr.append((ed, t))
        print(f"\n## {day} exits={len(day_tr)}")
        rc: Counter = Counter()
        pnl_r: dict[str, float] = defaultdict(float)
        for ed, t in day_tr:
            reason = str(t.get("reason") or t.get("exit_reason") or "?")
            side = str(t.get("side") or "")
            key = f"{side}/{reason}"
            rc[key] += 1
            pnl_r[key] += float(t.get("pnl") or t.get("pnl_u") or 0.0)
        for k, n in rc.most_common():
            print(f"  {k:<28} n={n} pnl={pnl_r[k]:+.1f}")

    # sample trade keys
    if trades:
        print("\ntrade keys:", sorted(trades[0].keys()))

    out = ROOT / "runs/bt_flows/_diag_jun26_cs2_mfb10_trades.json"
    out.write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
