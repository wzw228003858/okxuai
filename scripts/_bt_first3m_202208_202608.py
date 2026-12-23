#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 · 停3分钟 · 2022-08 → 2026-08 + 每日权益 CSV.

entry_block_first_sec=180 (:00–:03 停开) + live last-8m (:52–:59).
Compound eq*0.95/8 · full-universe open24 · displace ON · hold18 · melt17.

Default: coarse 1H (SL-before-TP on dual). Set BT_INTRA=1 for intrabar drill.
User-specified window (not default r12).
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

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
BLOCK_FIRST = int(float(os.environ.get("BT_BLOCK_FIRST") or 180))
USE_INTRA = os.environ.get("BT_INTRA", "").strip().lower() in {"1", "true", "yes", "on"}

T0 = datetime(2022, 8, 1, 0, 0, tzinfo=BJ)
T1 = datetime(2026, 9, 1, 0, 0, tzinfo=BJ)  # exclusive end → through Aug 31

FLOW = ROOT / "runs" / "bt_flows"
MODE = "intrabar" if USE_INTRA else "coarse"
TAG = f"F_sl10_202208_202608_first3m_{MODE}_eq{int(EQ0)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
DAILY = FLOW / f"{TAG}_daily.csv"


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    aligned = [
        "F_sl10 compound eq*0.95/8",
        "full universe load_panel_wide",
        "open24 Top250 gate displace",
        f"entry_block_first_sec={BLOCK_FIRST}",
        "entry_block_last_sec=480",
        "hold18 melt17 consecSL3→12hflat SL-cool1h",
    ]
    approx = [
        "no hist ticker Top250 snapshot (1H quoteVol+open24 approx)",
    ]
    if USE_INTRA:
        aligned.append("intrabar dual-touch drill")
    else:
        approx.append("coarse 1H dual-touch → SL before TP")

    print(
        f"parity first3m {MODE} | "
        f"aligned={aligned} approx={approx}",
        flush=True,
    )
    print("loading panel...", flush=True)
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()

    t0 = int(T0.timestamp() * 1000)
    t1 = int(T1.timestamp() * 1000)
    maps = h18._trim(maps, t0 - 2 * bt.DAY_MS, t1)
    stamps_all = ob._all_hour_stamps(maps)
    stamps = [t for t in stamps_all if t0 <= t < t1]
    del stamps_all
    gc.collect()
    if len(stamps) < 24:
        print("no stamps in window", flush=True)
        return 2

    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d %H:%M}"
        f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d %H:%M}"
    )
    print(
        f"hours={len(stamps)} range={rng} eq0={EQ0} block_first={BLOCK_FIRST}s "
        f"daily→{DAILY}",
        flush=True,
    )

    ib = None
    if USE_INTRA:
        from bt_intrabar import IntraBarResolver  # noqa: E402

        ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
        ib.drop_cache_daily = True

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
        entry_block_first_sec=BLOCK_FIRST,
        entry_block_last_sec=480,
        daily_path=DAILY,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
        poll_sec=30.0,
    )
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    ye: dict[str, float] = {}
    ym: dict[str, float] = {}
    for row in r.get("daily") or []:
        d = str(row.get("day") or "")
        if len(d) >= 7 and row.get("mtm") is not None:
            ye[d[:4]] = float(row["mtm"])
            ym[d[:7]] = float(row["mtm"])

    summary = {
        "tag": TAG,
        "mode": MODE,
        "eq0": EQ0,
        "entry_block_first_sec": BLOCK_FIRST,
        "entry_block_last_sec": 480,
        "window": "2022-08→2026-08",
        "n_hours": len(stamps),
        "range": r.get("range") or rng,
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_skip_displace": r.get("n_skip_displace"),
        "blew": r.get("blew"),
        "year_end_mtm": ye,
        "month_end_mtm": ym,
        "daily_csv": str(DAILY),
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": {"aligned": aligned, "approx": approx},
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"range={summary['range']} hours={len(stamps)}",
        f"pnl={summary['pnl']} ret%={summary['ret_pct']} "
        f"eq_end={summary['equity_end']} dd%={summary['dd']}",
        f"enter={summary['n_enter']} tp={summary['n_tp']} sl={summary['n_sl']} "
        f"maxhold={summary['n_maxhold']} win%={summary['win_exit_pct']}",
        f"year_end_mtm={ye}",
        f"daily_csv={DAILY}",
        f"json={OUT}",
    ]
    text = "\n".join(lines)
    TXT.write_text(text + "\n", encoding="utf-8")
    print(text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
