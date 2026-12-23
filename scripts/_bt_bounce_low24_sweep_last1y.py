#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: skip entry if bounce from 24h low > 3%/5%/8% (even if on board).

Live pack parity: 8slot, TP3/SL10, hold18, min_abs≥10%, intrabar, compound.
"""
from __future__ import annotations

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
MAX_SLOTS = int(os.environ.get("BT_SLOTS") or 8)
WORKERS = int(os.environ.get("BT_WORKERS") or 6)

CASES = [
    (0.0, "baseline"),
    (0.03, "bounce≤3%"),
    (0.05, "bounce≤5%"),
    (0.08, "bounce≤8%"),
]


def run_one(
    maps,
    stamps,
    intrabar: IntraBarResolver,
    max_bounce: float,
) -> dict:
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
        intrabar=intrabar,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        max_bounce_from_low24=max_bounce,
    )
    return {
        "max_bounce_from_low24": max_bounce,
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


def main() -> int:
    out = ROOT / "runs" / "bt_flows" / f"live_bounce_low24_sweep_last1y_eq{int(EQ0)}.json"
    txt = out.with_suffix(".txt")

    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = last - 365 * bt.DAY_MS
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"jobs={len(CASES)} workers={WORKERS} hours={len(stamps)} "
        f"eq0={EQ0} slots={MAX_SLOTS} range={rng}",
        flush=True,
    )

    rows: list[dict] = []
    base_pnl = None
    for max_bounce, label in CASES:
        intrabar = IntraBarResolver(
            offline=False, keep_from_ms=int(t0), http_workers=WORKERS
        )
        print(f"run {label} max_bounce={max_bounce:.0%}…", flush=True)
        row = run_one(maps, stamps, intrabar, max_bounce)
        row["label"] = label
        rows.append(row)
        if max_bounce <= 0:
            base_pnl = float(row.get("pnl") or 0)
        try:
            intrabar.drop_cache()
        except Exception:
            pass

    for row in rows:
        pnl = float(row.get("pnl") or 0)
        row["vs_baseline"] = round(pnl - float(base_pnl or 0), 2)

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": (
            "last-1y intrabar; live 8slot pack; deny/cool OFF; "
            "bounce=(entry_px-low24)/low24 skip if > threshold; "
            "low24=min(1H low) over rolling 24h incl current hour bar (BT approx)"
        ),
        "range": rng,
        "rows": rows,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== last1y bounce-from-low24 filter (eq0={EQ0} slots={MAX_SLOTS}) ===",
        f"range: {rng}",
        "",
        f"{'label':>12} {'bounce':>7} {'pnl':>12} {'dd%':>7} {'ent':>6} "
        f"{'skip_bnc':>9} {'vs_base':>10}",
    ]
    for row in rows:
        lines.append(
            f"{row['label']:>12} {row['max_bounce_from_low24']*100:6.0f}% "
            f"{float(row['pnl'] or 0):+12.1f} {float(row['dd'] or 0):7.1f} "
            f"{int(row.get('n_enter') or 0):6d} "
            f"{int(row.get('n_skip_bounce') or 0):9d} "
            f"{float(row.get('vs_baseline') or 0):+10.1f}"
        )
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
