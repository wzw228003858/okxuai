#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse combo screen on trend_side: softSL × melt × range_cap × flip_flat.

2021→now, no topup, no intrabar. Rank by win% then DD then pnl.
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

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_trend_side_combo_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, soft_cap, melt, range_side_cap, flip_flat)
# range_side_cap 0 → default max_slots//2 (=4)
COMBOS = (
    ("base", 0, 0.17, 0, False),
    ("s2", 2, 0.17, 0, False),
    ("s3", 3, 0.17, 0, False),
    ("m12", 0, 0.12, 0, False),
    ("m10", 0, 0.10, 0, False),
    ("s2_m12", 2, 0.12, 0, False),
    ("s3_m12", 3, 0.12, 0, False),
    ("s2_m10", 2, 0.10, 0, False),
    ("s2_m12_r2", 2, 0.12, 2, False),
    ("s2_m12_ff", 2, 0.12, 0, True),
    ("s2_m12_r2_ff", 2, 0.12, 2, True),
    ("s3_m12_r2_ff", 3, 0.12, 2, True),
)

_WORKER: dict = {}


def _init(t0: int, last: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _job(args: tuple) -> dict:
    label, soft, melt, rcap, flip = args
    bt.GATES["min_abs_ret"] = 0.10
    stamps = _WORKER["stamps"]
    r = a6.simulate_6slot(
        _WORKER["maps"],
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
        intrabar=None,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=float(melt),
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_soft_cap=int(soft),
        daily_sl_soft_mult=0.5,
        trend_dir=True,
        board_displace_filter=False,
        trend_range_side_cap=int(rcap),
        trend_flip_flat=bool(flip),
    )
    return {
        "label": label,
        "soft_cap": soft,
        "melt": melt,
        "range_side_cap": rcap if rcap > 0 else MAX_SLOTS // 2,
        "flip_flat": flip,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_enter_soft": r.get("n_enter_soft"),
        "n_day_sl_soft": r.get("n_day_sl_soft"),
        "n_day_melt": r.get("n_day_melt"),
        "n_trend_flip_flat": r.get("n_trend_flip_flat"),
        "n_trend_flip_legs": r.get("n_trend_flip_legs"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    t_floor = int(FLOOR.timestamp() * 1000)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = max(t_floor, int(stamps_all[0]))
    del maps, stamps_all
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    jobs = list(COMBOS)
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 6), 12, len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} "
        f"trend_side combos coarse no_topup",
        flush=True,
    )
    for c in COMBOS:
        print(
            f"  {c[0]}: soft={c[1]} melt={c[2]:.0%} rcap={c[3] or 4} flip={c[4]}",
            flush=True,
        )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(int(t0), int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row.get('pnl') or 0):+.1f} "
                f"dd={row.get('dd')}% win={row.get('win_exit_pct')}% "
                f"end={row.get('equity_end')} softE={row.get('n_enter_soft')} "
                f"melt={row.get('n_day_melt')} flip={row.get('n_trend_flip_flat')}",
                flush=True,
            )

    by = {r["label"]: r for r in rows}
    base_pnl = float(by["base"].get("pnl") or 0)
    base_dd = float(by["base"].get("dd") or 0)
    for r in rows:
        r["vs_base_pnl"] = round(float(r.get("pnl") or 0) - base_pnl, 2)
        r["vs_base_dd"] = round(float(r.get("dd") or 0) - base_dd, 2)

    # Prefer lower DD among decent win; then pnl. Primary: dd asc, win desc, pnl desc
    # User cares DD too big — rank: dd first (lower better), then win, then pnl
    ranked = sorted(
        rows,
        key=lambda r: (
            float(r.get("dd") or 99),
            -float(r.get("win_exit_pct") or 0),
            -float(r.get("pnl") or 0),
        ),
    )
    best_dd = ranked[0]["label"]
    ranked_win = sorted(
        rows,
        key=lambda r: (
            float(r.get("win_exit_pct") or 0),
            -float(r.get("dd") or 0),
            float(r.get("pnl") or 0),
        ),
        reverse=True,
    )
    best_win = ranked_win[0]["label"]

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g} NO topup",
        "parity": (
            "COARSE trend_side 2021→now; combos softSL/melt/range_cap/flip_flat; "
            "no intrabar — NOT live-ready"
        ),
        "range": rng,
        "best_by_dd": best_dd,
        "best_by_win": best_win,
        "by_label": by,
        "ranked_by_dd": [r["label"] for r in ranked],
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== trend_side combo COARSE 2021→now (eq0={EQ0}) ===",
        f"range: {rng}",
        "rank_dd: lower DD → higher win% → higher pnl",
        "",
        f"{'label':>14} {'soft':>4} {'melt':>5} {'rcap':>4} {'ff':>3} "
        f"{'win%':>7} {'pnl':>12} {'dd%':>7} {'vsPnL':>10} {'vsDD':>7}",
    ]
    for r in ranked:
        mark = " <<" if r["label"] == best_dd else ""
        lines.append(
            f"{r['label']:>14} {int(r['soft_cap']):4d} {float(r['melt']):5.0%} "
            f"{int(r['range_side_cap']):4d} {'Y' if r['flip_flat'] else 'N':>3} "
            f"{float(r.get('win_exit_pct') or 0):6.1f}% "
            f"{float(r.get('pnl') or 0):+12.1f} {float(r.get('dd') or 0):7.1f} "
            f"{float(r.get('vs_base_pnl') or 0):+10.1f} "
            f"{float(r.get('vs_base_dd') or 0):+7.1f}{mark}"
        )
    lines.append("")
    lines.append(f"best_by_dd: {best_dd}")
    lines.append(f"best_by_win: {best_win}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
