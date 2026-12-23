#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: trend_side base vs BTC day-drop stop-long vs bull=block.

2021→now, no topup, no intrabar. Also print BJ year-end equity 2021–2024.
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
OUT = FLOW / f"live_btc_day_gate_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, bull_mode, btc_day_ret_stop_long, soft_cap, melt)
VARIANTS = (
    ("base_bull_long", "long", 0.0, 0, 0.17),
    ("stop5_long", "long", 0.05, 0, 0.17),
    ("bull_block", "block", 0.0, 0, 0.17),
    ("s2_m10", "long", 0.0, 2, 0.10),
    ("s2_m10_stop5", "long", 0.05, 2, 0.10),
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


def _year_ends(daily: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in daily or []:
        day = str(row.get("day") or "")
        if len(day) < 4:
            continue
        y = day[:4]
        if y in {"2021", "2022", "2023", "2024", "2025", "2026"}:
            mtm = row.get("mtm")
            if mtm is not None:
                out[y] = float(mtm)
    return out


def _job(args: tuple) -> dict:
    label, bull_mode, stop5, soft, melt = args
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
        trend_bull_mode=str(bull_mode),
        btc_day_ret_stop_long=float(stop5),
    )
    ye = _year_ends(r.get("daily") or [])
    return {
        "label": label,
        "bull_mode": bull_mode,
        "btc_day_ret_stop_long": stop5,
        "soft_cap": soft,
        "melt": melt,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_enter_short": r.get("n_enter_short"),
        "n_skip_btc_day_long": r.get("n_skip_btc_day_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "win_exit_pct": r.get("win_exit_pct"),
        "year_end": ye,
    }


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    gc.collect()
    last = max(max(m) for m in maps0.values() if m)
    t0 = int(FLOOR.timestamp() * 1000)
    n_jobs = len(VARIANTS)
    workers = min(5, max(1, (os.cpu_count() or 8) - 2), n_jobs)
    print(
        f"jobs={n_jobs} workers={workers} t0={datetime.fromtimestamp(t0/1000, BJ)} "
        f"last={datetime.fromtimestamp(last/1000, BJ)} eq0={EQ0}",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, v): v[0] for v in VARIANTS}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {lab}: {e}", flush=True)
                continue
            rows.append(row)
            ye = row.get("year_end") or {}
            print(
                f"{row['label']:18s} win={row.get('win_exit_pct')} "
                f"pnl={row.get('pnl')} end={row.get('equity_end')} "
                f"dd={row.get('dd')} long={row.get('n_enter_long')} "
                f"skip_btc={row.get('n_skip_btc_day_long')} "
                f"ye21={ye.get('2021')} ye22={ye.get('2022')} "
                f"ye23={ye.get('2023')} ye24={ye.get('2024')}",
                flush=True,
            )
    rows.sort(key=lambda x: (-float(x.get("win_exit_pct") or 0), float(x.get("dd") or 99)))
    payload = {
        "eq0": EQ0,
        "t0_ms": t0,
        "last_ms": last,
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H universe via load_panel_wide",
                "compound eq*0.95/n",
                "F pack tp3/sl10 hold18 anytime8 melt block-only",
                "trend_dir bull/bear/range",
            ],
            "approx": [
                "coarse 1H no intrabar (SL-before-TP on dual touch)",
                "no historical Top250 ticker snapshot — open24+min_vol gate",
                "btc_day_ret_stop_long uses prior complete BJ-day BTC close/close",
            ],
        },
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "label | win% | pnl | end | DD | long | skip_btc | ye21 | ye22 | ye23 | ye24",
        "-" * 100,
    ]
    for r in rows:
        ye = r.get("year_end") or {}
        lines.append(
            f"{r['label']:18s} | {r.get('win_exit_pct')} | {r.get('pnl')} | "
            f"{r.get('equity_end')} | {r.get('dd')} | {r.get('n_enter_long')} | "
            f"{r.get('n_skip_btc_day_long')} | {ye.get('2021')} | {ye.get('2022')} | "
            f"{ye.get('2023')} | {ye.get('2024')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print(TXT.read_text(encoding="utf-8"), flush=True)


if __name__ == "__main__":
    main()
