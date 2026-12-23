#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y bounce-from-low24 filter: parallel 3%/5%/8% (baseline reused).

Baseline: runs/bt_flows/live_8slot_hold18_last1y.json (eq0=500, 8slot).
"""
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
OUT = ROOT / "runs" / "bt_flows" / f"live_bounce_low24_sweep_last1y_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

JOBS = (
    (0.03, "bounce≤3%"),
    (0.05, "bounce≤5%"),
    (0.08, "bounce≤8%"),
)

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
    max_bounce, label = args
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
        max_bounce_from_low24=float(max_bounce),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "max_bounce_from_low24": float(max_bounce),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_skip_bounce": r.get("n_skip_bounce"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _load_baseline() -> dict:
    if not BASELINE_JSON.is_file():
        raise SystemExit(f"missing baseline: {BASELINE_JSON}")
    data = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    r = data.get("result") or data
    return {
        "label": "baseline",
        "max_bounce_from_low24": 0.0,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_skip_bounce": 0,
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "source": str(BASELINE_JSON),
    }


def main() -> int:
    baseline = _load_baseline()
    base_pnl = float(baseline.get("pnl") or 0)

    print("probe stamps…", flush=True)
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
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} slots={MAX_SLOTS} "
        f"baseline=reuse {BASELINE_JSON.name}",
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
                f"dd={row['dd']}% ent={row['n_enter']} skip_bounce={row['n_skip_bounce']}",
                flush=True,
            )

    order = {"baseline": 0, "bounce≤3%": 1, "bounce≤5%": 2, "bounce≤8%": 3}
    rows.sort(key=lambda x: order.get(x["label"], 9))
    baseline["vs_baseline"] = 0.0

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": (
            "last-1y intrabar; live 8slot pack; deny/cool OFF; "
            "skip if (entry_px-low24)/low24 > threshold; "
            "low24=min(1H low) rolling 24h incl current hour (BT approx)"
        ),
        "range": rng,
        "baseline_source": str(BASELINE_JSON),
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== last1y bounce-from-low24 (eq0={EQ0} slots={MAX_SLOTS}) ===",
        f"range: {rng}",
        f"baseline: reused {BASELINE_JSON.name}",
        "",
        f"{'label':>12} {'max':>5} {'pnl':>12} {'end_eq':>12} {'dd%':>7} "
        f"{'ent':>6} {'skip':>7} {'vs_base':>10}",
    ]
    for row in rows:
        lines.append(
            f"{row['label']:>12} {row['max_bounce_from_low24']*100:4.0f}% "
            f"{float(row['pnl'] or 0):+12.1f} {float(row['equity_end'] or 0):12.1f} "
            f"{float(row['dd'] or 0):7.1f} {int(row.get('n_enter') or 0):6d} "
            f"{int(row.get('n_skip_bounce') or 0):7d} "
            f"{float(row.get('vs_baseline') or 0):+10.1f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
