#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y COARSE: 现网 melt17% vs s2_m10_ls3f (no intrabar)."""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_vs_s2_m10_ls3f_last1y_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

JOBS = ("live_melt17", "s2_m10_ls3f")

_WORKER: dict = {}


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - TREND_PAD, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _max_loss_streak(daily: list[dict]) -> dict:
    best_n = 0
    best_loss = 0.0
    best_a = best_b = ""
    i = 0
    rows = list(daily or [])
    while i < len(rows):
        if float(rows[i].get("day_pnl") or 0) >= 0:
            i += 1
            continue
        j = i
        loss = 0.0
        while j < len(rows) and float(rows[j].get("day_pnl") or 0) < 0:
            loss += float(rows[j].get("day_pnl") or 0)
            j += 1
        n = j - i
        if n > best_n or (n == best_n and loss < best_loss):
            best_n, best_loss = n, loss
            best_a = str(rows[i].get("day") or "")
            best_b = str(rows[j - 1].get("day") or "")
        i = j
    return {
        "max_loss_streak": best_n,
        "max_loss_streak_pnl": round(best_loss, 1),
        "max_loss_streak_range": f"{best_a}..{best_b}" if best_a else "",
    }


def _job(label: str) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    bt.GATES["min_abs_ret"] = 0.10
    daily = FLOW / f"{label}_last1y_coarse_eq{int(EQ0)}_daily.csv"
    kw: dict = dict(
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
        daily_path=daily,
        intrabar=None,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
    )
    if label == "live_melt17":
        r = a6.simulate_6slot(
            maps,
            stamps,
            set(),
            daily_loss_frac=0.17,
            trend_dir=False,
            **kw,
        )
    else:
        r = a6.simulate_6slot(
            maps,
            stamps,
            set(),
            daily_loss_frac=0.10,
            daily_sl_soft_cap=2,
            daily_sl_soft_mult=0.5,
            trend_dir=True,
            board_displace_filter=False,
            loss_day_streak_cap=3,
            loss_day_streak_flat=True,
            **kw,
        )
    st = _max_loss_streak(r.get("daily") or [])
    return {
        "label": label,
        "daily_csv": str(daily),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_day_sl_soft": r.get("n_day_sl_soft"),
        "n_skip_loss_streak": r.get("n_skip_loss_streak"),
        "n_loss_streak_flat": r.get("n_loss_streak_flat"),
        "range": r.get("range"),
        **st,
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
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

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 2), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} intrabar=off coarse",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, lab): lab for lab in JOBS}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {lab}: {e}", flush=True)
                continue
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"end={row['equity_end']} dd={row['dd']}% "
                f"maxLS={row.get('max_loss_streak')}d "
                f"win={row.get('win_exit_pct')}",
                flush=True,
            )

    by = {r["label"]: r for r in rows}
    live = by.get("live_melt17") or {}
    live_pnl = float(live.get("pnl") or 0)
    for r in rows:
        r["vs_live_pnl"] = round(float(r.get("pnl") or 0) - live_pnl, 2)

    payload = {
        "eq0": EQ0,
        "range": rng,
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H load_panel_wide",
                "compound eq*0.95/8",
                "F pack tp3/sl10 hold18 anytime8 consecSL3→12h flat",
                "live_melt17 = recommend_F_sl10 day melt 17% block-only short-only",
            ],
            "diff_s2_m10_ls3f": [
                "trend_dir bull/long bear/short range/both",
                "melt 10% + softSL≥2 ×0.5",
                "loss_day_streak_cap=3 + flatten",
            ],
            "approx": [
                "coarse 1H no intrabar (SL-before-TP on dual touch)",
                "no historical ticker Top250 — open24+min_vol gate",
            ],
        },
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== last1y COARSE 现网 melt17 vs s2_m10_ls3f (eq0={EQ0}) {rng} ===",
        "label | pnl | end | dd | win% | maxLoss | vs_live | daily_csv",
        "-" * 100,
    ]
    for lab in JOBS:
        r = by.get(lab) or {}
        lines.append(
            f"{lab:14s} | {r.get('pnl')} | {r.get('equity_end')} | {r.get('dd')} | "
            f"{r.get('win_exit_pct')} | {r.get('max_loss_streak')}d "
            f"{r.get('max_loss_streak_range')} | {r.get('vs_live_pnl')} | "
            f"{Path(str(r.get('daily_csv') or '')).name}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(TXT.read_text(encoding="utf-8"), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
