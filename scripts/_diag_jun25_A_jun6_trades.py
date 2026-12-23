#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jun25 A: dump keep_trades around first-diff day 2025-06-06 (current engine)."""
from __future__ import annotations

import gc
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_jun25_A_jun6_trades.json"
TXT = FLOW / "F_diag_jun25_A_jun6_trades.txt"
REC = ROOT / "runs" / "recommend_F_flip05_trail.json"

OVERLAY = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
}


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _bj(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000.0, BJ).strftime("%Y-%m-%d %H:%M")


def main() -> int:
    rec = json.loads(REC.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    soft = 0.01
    t0 = _ms("2025-06-01")
    last = _ms("2025-07-01") - bt.HOUR_MS
    keep_ms = t0

    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") or 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(stack.get("max_abs_ret") or 0.0),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False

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
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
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
        day_flow_btc_thr=soft,
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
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
        day_regime_red_thr=soft,
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        keep_trades=True,
    )
    kw.update(OVERLAY)
    print(f"START jun25 A keep_trades stamps={len(stamps)}", flush=True)
    r = a6.simulate_6slot(**kw)
    trades = list(r.get("trades") or [])
    eq = float(r.get("equity_end") or 0)
    print(f"DONE eq={eq:.2f} n_trades={len(trades)}", flush=True)

    def day_of(tr: dict) -> str:
        ts = int(tr.get("entry_ts") or tr.get("t_entry") or tr.get("ts") or 0)
        if ts <= 0:
            return ""
        return datetime.fromtimestamp(ts / 1000.0, BJ).strftime("%Y-%m-%d")

    # normalize keys across trade shapes
    def norm(tr: dict) -> dict:
        ets = int(tr.get("entry_ts") or tr.get("t_entry") or 0)
        xts = int(tr.get("exit_ts") or tr.get("t_exit") or 0)
        return {
            "inst": str(tr.get("inst") or tr.get("instrument") or ""),
            "side": str(tr.get("side") or tr.get("posSide") or ""),
            "entry_ts": ets,
            "exit_ts": xts,
            "entry_bj": _bj(ets) if ets else "",
            "exit_bj": _bj(xts) if xts else "",
            "entry_px": tr.get("entry") or tr.get("entry_px"),
            "exit_px": tr.get("exit") or tr.get("exit_px"),
            "reason": str(tr.get("reason") or tr.get("exit_reason") or ""),
            "pnl": tr.get("pnl") or tr.get("pnl_usdt"),
            "raw_keys": sorted(tr.keys()),
        }

    by_day: dict[str, list] = {}
    for tr in trades:
        d = day_of(tr)
        by_day.setdefault(d, []).append(norm(tr))

    focus = ["2025-06-05", "2025-06-06", "2025-06-07"]
    lines = [
        f"eq_end={eq:.4f} n_trades={len(trades)}",
        f"skip_keys sample: {[k for k in r if str(k).startswith('n_skip')][:20]}",
    ]
    for d in focus:
        rows = by_day.get(d) or []
        lines.append(f"\n## {d} entries={len(rows)}")
        for i, tr in enumerate(rows, 1):
            lines.append(
                f"  {i:02d} {tr['entry_bj']} {tr['side']:5} {tr['inst'].split('-')[0]:8} "
                f"px={tr['entry_px']} -> {tr['exit_bj']} {tr['reason']} pnl={tr['pnl']}"
            )

    # also dump skip counters
    skips = {k: r.get(k) for k in sorted(r) if str(k).startswith("n_skip")}
    payload = {
        "equity_end": eq,
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "skips": skips,
        "focus_days": {d: by_day.get(d) or [] for d in focus},
        "trade_key_sample": (norm(trades[0])["raw_keys"] if trades else []),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(TXT.read_text(encoding="utf-8"))
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
