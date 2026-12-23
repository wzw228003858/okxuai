#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: melt17% 不跨日 — block vs half_flat vs full_flat on trigger."""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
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
MAX_SLOTS = int(os.environ.get("BT_SLOTS") or 8)
MELT_FRAC = 0.17
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_melt17_flat_last1y_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

JOBS = [
    ("block", "melt17%_block", FLOW / f"live_melt17_block_last1y_eq{int(EQ0)}_daily.csv"),
    ("half_flat", "melt17%_half", FLOW / f"live_melt17_half_last1y_eq{int(EQ0)}_daily.csv"),
    ("full_flat", "melt17%_full", FLOW / f"live_melt17_full_last1y_eq{int(EQ0)}_daily.csv"),
]

_WORKER: dict = {}


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _job(args: tuple) -> dict:
    on_trigger, label, daily = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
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
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT_FRAC,
        daily_loss_cross_day=False,
        daily_loss_on_trigger=on_trigger,
        daily_path=daily,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "daily_loss_on_trigger": on_trigger,
        "daily_loss_frac": MELT_FRAC,
        "daily_loss_cross_day": False,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_day_melt": r.get("n_day_melt"),
        "n_day_melt_unfreeze": r.get("n_day_melt_unfreeze"),
        "n_skip_day_melt": r.get("n_skip_day_melt"),
        "n_melt_flat_events": r.get("n_melt_flat_events"),
        "n_melt_flat_legs": r.get("n_melt_flat_legs"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "daily_path": str(daily),
    }


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    del maps, stamps_all
    gc.collect()

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 3), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} "
        f"melt={MELT_FRAC*100:.0f}% 不跨日 triggers={ [j[0] for j in JOBS] }",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"dd={row['dd']}% melt={row['n_day_melt']} "
                f"flat_ev={row.get('n_melt_flat_events')} flat_legs={row.get('n_melt_flat_legs')} "
                f"daily={row.get('daily_path')}",
                flush=True,
            )

    order = {"block": 0, "half_flat": 1, "full_flat": 2}
    rows.sort(key=lambda x: order.get(str(x.get("daily_loss_on_trigger")), 9))
    block_pnl = float(next((r["pnl"] for r in rows if r["daily_loss_on_trigger"] == "block"), 0) or 0)
    for row in rows:
        row["vs_block"] = round(float(row.get("pnl") or 0) - block_pnl, 2)

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": (
            "last-1y intrabar; melt17% 不跨日 MTM; on trigger: block | half_flat | full_flat; "
            "half=close worst half by unrealized ret"
        ),
        "range": rng,
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== melt17% flat on trigger (eq0={EQ0}) ===",
        f"range: {rng}",
        "",
        f"{'label':>16} {'trigger':>10} {'pnl':>12} {'end_eq':>12} {'dd%':>7} "
        f"{'melt':>5} {'flat_ev':>7} {'flat_lg':>7} {'vs_block':>10}",
    ]
    for row in rows:
        lines.append(
            f"{row['label']:>16} {str(row['daily_loss_on_trigger']):>10} "
            f"{float(row['pnl'] or 0):+12.1f} {float(row['equity_end'] or 0):12.1f} "
            f"{float(row['dd'] or 0):7.1f} {int(row.get('n_day_melt') or 0):5d} "
            f"{int(row.get('n_melt_flat_events') or 0):7d} "
            f"{int(row.get('n_melt_flat_legs') or 0):7d} "
            f"{float(row.get('vs_block') or 0):+10.1f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
