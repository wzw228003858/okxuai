#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网 v0.5.60 F_sl10 · 最近1年 · 下钻 + 每日权益.

Same pack as live; compound eq*0.95/8 seed 500; full universe; intrabar drill.
"""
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
MAX_SLOTS = 8
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
LABEL = "live_v0560_fsl10"
OUT = FLOW / f"{LABEL}_last1y_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
DAILY = FLOW / f"{LABEL}_last1y_intrabar_eq{int(EQ0)}_daily.csv"


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        "parity: v0.5.61 F_sl10 live | last-1y | intrabar | "
        "aligned=[full universe, compound eq*0.95/8, live gates no bull-block] "
        "approx=[no hist Top250]",
        flush=True,
    )
    print("loading panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    del stamps_all
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"hours={len(stamps)} range={rng} eq0={EQ0} daily→{DAILY}",
        flush=True,
    )
    if "BTC-USDT-SWAP" not in maps:
        print("FAIL: BTC-USDT-SWAP missing", flush=True)
        return 2

    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = 0.10

    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=DAILY,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=True,
        fullbook_loss_frac=0.75,
        fullbook_loss_flat=True,
        fullbook_loss_hold_h=1.0,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    summary = {
        "label": LABEL,
        "pack": "v0.5.61 F_sl10",
        "window": "last1y",
        "eq0": EQ0,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_skip_displace": r.get("n_skip_displace"),
        "n_skip_trend": r.get("n_skip_trend"),
        "n_fullbook_trip": r.get("n_fullbook_trip"),
        "n_skip_fullbook": r.get("n_skip_fullbook"),
        "n_day_melt": r.get("n_day_melt"),
        "n_hours_by_regime": r.get("n_hours_by_regime"),
        "daily_csv": str(DAILY),
        "range": r.get("range") or rng,
        "parity": {
            "aligned": [
                "F_sl10 v0.5.60 gates",
                "full universe",
                "compound eq*0.95/8",
                "intrabar dual-touch",
            ],
            "approx": ["no hist Top250"],
        },
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    pnl = float(summary["pnl"] or 0)
    dd = float(summary["dd"] or 0)
    lines = [
        "=== 现网 v0.5.60 F_sl10 INTRABAR 最近1年 ===",
        f"range={summary['range']} eq0={EQ0}",
        f"pnl={pnl:+.1f} end={summary['equity_end']} dd={dd}% win={summary['win_exit_pct']}%",
        f"enter={summary['n_enter']} long={summary['n_enter_long']} "
        f"tp={summary['n_tp']} sl={summary['n_sl']} "
        f"intrabar={summary['n_intrabar']} fallback={summary['n_intrabar_fallback']}",
        f"skip_trend={summary['n_skip_trend']} skip_displace={summary['n_skip_displace']} "
        f"fullbook_trip={summary['n_fullbook_trip']} melt={summary['n_day_melt']}",
        f"regime_hours={summary['n_hours_by_regime']}",
        f"daily_csv={DAILY}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
