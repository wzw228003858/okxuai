#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y intrabar: 6 vs 8 slot with 5% daily loss melt (resume at BJ 0:00).

Same pack as live: hold18, no window, min_abs>=10%, SL inst cool 1h,
consec SL 3→12h flat, compound eq*0.95/n.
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
MELT = float(os.environ.get("BT_DAY_MELT") or 0.05)
WORKERS = int(os.environ.get("BT_WORKERS") or 6)
OUT = ROOT / "runs" / "bt_flows" / f"live_day_melt5_6v8_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_day_melt5_6v8_last1y_eq{int(round(EQ0))}.txt"

BASELINE = {
    6: {"pnl": 698585.02, "dd": 93.31, "equity_end": 699085.02},
    8: {"pnl": 862913.26, "dd": 82.02, "equity_end": 863413.26},
}


def _run(slots: int, maps, stamps, ib) -> dict:
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    bt.GATES["min_abs_ret"] = 0.10
    daily = (
        ROOT
        / "runs"
        / "bt_flows"
        / f"live_{slots}slot_day_melt5_eq{int(round(EQ0))}_daily.csv"
    )
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        eq0=EQ0,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=int(slots),
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
    )
    return {
        "slots": int(slots),
        "daily_loss_frac": MELT,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_skip_day_melt": r.get("n_skip_day_melt"),
        "n_day_melt": r.get("n_day_melt"),
        "n_skip_consec": r.get("n_skip_consec"),
        "n_consec_flat": r.get("n_consec_flat"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "daily_path": str(daily),
    }


def main() -> int:
    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"jobs=2 workers={WORKERS} intrabar range={rng} eq0={EQ0} "
        f"day_melt={MELT:.0%} reset=BJ_0:00",
        flush=True,
    )

    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=WORKERS)
    rows = []
    for slots in (6, 8):
        print(f"run {slots}slot melt {MELT:.0%}…", flush=True)
        row = _run(slots, maps, stamps, ib)
        base = BASELINE[slots]
        row["delta_pnl_vs_no_melt"] = round(float(row["pnl"] or 0) - float(base["pnl"]), 2)
        row["delta_dd_vs_no_melt"] = round(float(row["dd"] or 0) - float(base["dd"]), 2)
        rows.append(row)
        print(
            f"DONE {slots}slot: pnl={row['pnl']:+.1f} end={row['equity_end']} "
            f"dd={row['dd']} melt_days={row['n_day_melt']} skip={row['n_skip_day_melt']}",
            flush=True,
        )

    report = {
        "rule": f"daily mtm loss >= {MELT:.0%} from BJ day-start -> no entries until next 0:00",
        "equity0": EQ0,
        "min_abs_ret": 0.10,
        "intrabar": "30m→15m→5m→1m→30s→1s",
        "range": rng,
        "baseline_no_melt": BASELINE,
        "variants": rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== last1y day-melt {MELT:.0%} (6 vs 8 slot, intrabar) ===",
        f"range={rng} eq0={EQ0}",
        f"{'slots':>5} {'pnl':>12} {'end':>12} {'dd':>7} {'meltD':>6} "
        f"{'skipM':>8} {'dPnL':>10} {'dDD':>6}",
    ]
    for r in rows:
        lines.append(
            f"{int(r['slots']):5d} {float(r['pnl'] or 0):+12.1f} "
            f"{float(r['equity_end'] or 0):12.1f} {float(r['dd'] or 0):7.1f} "
            f"{int(r.get('n_day_melt') or 0):6d} "
            f"{int(r.get('n_skip_day_melt') or 0):8d} "
            f"{float(r.get('delta_pnl_vs_no_melt') or 0):+10.1f} "
            f"{float(r.get('delta_dd_vs_no_melt') or 0):+6.1f}"
        )
    lines += ["", f"wrote {OUT}"]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
