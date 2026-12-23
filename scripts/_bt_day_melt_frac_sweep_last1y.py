#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: sweep daily_loss_frac (不跨日) around 15% — entries only block."""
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
BASELINE_JSON = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y.json"
OUT = ROOT / "runs" / "bt_flows" / f"live_day_melt_frac_sweep_last1y_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

FRACS = [0.13, 0.14, 0.15, 0.16, 0.17]
JOBS = [(f, f"melt{f*100:.0f}%_不跨日") for f in FRACS]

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
    frac, label = args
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
        daily_loss_frac=float(frac),
        daily_loss_cross_day=False,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "daily_loss_frac": float(frac),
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
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _load_baseline() -> dict:
    data = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    r = data.get("result") or data
    return {
        "label": "baseline",
        "daily_loss_frac": 0.0,
        "daily_loss_cross_day": None,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_day_melt": 0,
        "n_day_melt_unfreeze": 0,
        "n_skip_day_melt": 0,
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "source": str(BASELINE_JSON),
    }


def main() -> int:
    baseline = _load_baseline()
    base_pnl = float(baseline.get("pnl") or 0)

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

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 5), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} "
        f"cool=不跨日 fracs={FRACS}",
        flush=True,
    )

    rows = [baseline]
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            row["vs_baseline"] = round(float(row.get("pnl") or 0) - base_pnl, 2)
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"dd={row['dd']}% melt={row['n_day_melt']} unfrz={row['n_day_melt_unfreeze']}",
                flush=True,
            )

    rows.sort(key=lambda x: float(x.get("daily_loss_frac") or -1))
    baseline["vs_baseline"] = 0.0

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": "last-1y intrabar; melt 不跨日; totalEq day loss; entries only",
        "range": rng,
        "baseline_source": str(BASELINE_JSON),
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== day-melt frac sweep 不跨日 (eq0={EQ0}) ===",
        f"range: {rng}",
        "",
        f"{'label':>14} {'frac':>5} {'pnl':>12} {'end_eq':>12} {'dd%':>7} "
        f"{'ent':>6} {'melt':>6} {'unfrz':>6} {'vs_base':>10}",
    ]
    for row in rows:
        frac = row.get("daily_loss_frac")
        frac_s = f"{float(frac)*100:.0f}%" if frac else "—"
        lines.append(
            f"{row['label']:>14} {frac_s:>5} "
            f"{float(row['pnl'] or 0):+12.1f} {float(row['equity_end'] or 0):12.1f} "
            f"{float(row['dd'] or 0):7.1f} {int(row.get('n_enter') or 0):6d} "
            f"{int(row.get('n_day_melt') or 0):6d} "
            f"{int(row.get('n_day_melt_unfreeze') or 0):6d} "
            f"{float(row.get('vs_baseline') or 0):+10.1f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
