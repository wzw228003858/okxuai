#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse sweep: ls3f base × melt frac × soft SL (last1y + 2021→now).

Not intrabar-finalist — SL-before-TP on dual touch. Full universe open24.
Default windows: last1y + 2021→now (r12 omitted here for wall-clock; set BT_R12=1).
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
OUT = FLOW / f"live_ls3f_melt_soft_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# label, melt, soft_cap, soft_mult
VARIANTS = (
    ("ls3f_m08_s2", 0.08, 2, 0.5),
    ("ls3f_m10_s2", 0.10, 2, 0.5),  # live default
    ("ls3f_m12_s2", 0.12, 2, 0.5),
    ("ls3f_m15_s2", 0.15, 2, 0.5),
    ("ls3f_m10_s3", 0.10, 3, 0.5),
    ("ls3f_m10_s2m75", 0.10, 2, 0.75),
    ("ls3f_m10_s0", 0.10, 0, 0.5),  # soft off
)

WINDOWS = ("last1y", "2021now")
if str(os.environ.get("BT_R12") or "").strip() in {"1", "true", "yes"}:
    WINDOWS = ("last1y", "2021now", "r12")  # type: ignore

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
    _WORKER["t0"] = t0
    _WORKER["last"] = last


def _max_loss_streak(daily: list[dict]) -> dict:
    best_n = 0
    best_loss = 0.0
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
        i = j
    return {"max_loss_streak": best_n, "max_loss_streak_pnl": round(best_loss, 2)}


def _job(payload: tuple) -> dict:
    win, label, melt, soft_cap, soft_mult = payload
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    bt.GATES["min_abs_ret"] = 0.10
    daily = FLOW / f"{label}_{win}_coarse_eq{int(EQ0)}_daily.csv"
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
        daily_path=daily,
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
        daily_sl_soft_cap=int(soft_cap),
        daily_sl_soft_mult=float(soft_mult),
        trend_dir=True,
        board_displace_filter=False,
        loss_day_streak_cap=3,
        loss_day_streak_flat=True,
    )
    st = _max_loss_streak(r.get("daily") or [])
    return {
        "window": win,
        "label": label,
        "melt": melt,
        "soft_cap": soft_cap,
        "soft_mult": soft_mult,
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
    last = int(stamps_all[-1])
    t0_1y = int(last - 365 * bt.DAY_MS)
    t0_21 = int(FLOOR.timestamp() * 1000)
    del maps, stamps_all
    gc.collect()

    jobs: list[tuple] = []
    # Separate workers per window range so trim is correct
    job_specs: list[tuple[str, int, int, tuple]] = []
    for win in WINDOWS:
        if win == "last1y":
            t0 = t0_1y
        else:
            t0 = t0_21
        for lab, melt, scap, smult in VARIANTS:
            jobs.append((win, lab, melt, scap, smult, t0, last))

    # Group by t0 for init
    by_t0: dict[int, list] = {}
    for win, lab, melt, scap, smult, t0, last_i in jobs:
        by_t0.setdefault(t0, []).append((win, lab, melt, scap, smult))

    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(16, cpu - 2)), 16))
    n_jobs = sum(len(v) for v in by_t0.values())
    print(
        f"jobs={n_jobs} workers={workers} eq0={EQ0} coarse no-intrabar "
        f"windows={list(WINDOWS)}",
        flush=True,
    )

    rows: list[dict] = []
    for t0, variants in by_t0.items():
        with ProcessPoolExecutor(
            max_workers=min(workers, len(variants)),
            initializer=_init,
            initargs=(t0, last),
        ) as ex:
            futs = {
                ex.submit(_job, (win, lab, melt, scap, smult)): (win, lab)
                for win, lab, melt, scap, smult in variants
            }
            for fut in as_completed(futs):
                key = futs[fut]
                try:
                    row = fut.result()
                except Exception as e:
                    print(f"FAIL {key}: {e}", flush=True)
                    continue
                rows.append(row)
                print(
                    f"DONE {row['window']} {row['label']}: "
                    f"pnl={float(row['pnl'] or 0):+.1f} end={row['equity_end']} "
                    f"dd={row['dd']}% soft={row.get('n_day_sl_soft')} "
                    f"melt={row.get('n_day_melt')}",
                    flush=True,
                )

    rows.sort(key=lambda r: (r.get("window") or "", -float(r.get("pnl") or 0)))
    payload = {
        "eq0": EQ0,
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H load_panel_wide",
                "ls3f: trend_dir stack long + ls3 flat + soft + melt",
                "compound eq*0.95/8",
            ],
            "approx": [
                "coarse 1H no intrabar (SL-before-TP dual touch)",
                "no hist Top250 ticker snapshot",
            ],
            "note": "Research scan only — not deploy flip without intrabar + r12",
        },
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== ls3f melt×soft coarse eq0={EQ0} ===",
        f"jobs={n_jobs} workers={workers}",
        "",
    ]
    for win in WINDOWS:
        lines.append(f"-- {win} --")
        for r in rows:
            if r.get("window") != win:
                continue
            lines.append(
                f"  {r['label']:18s} melt={r['melt']:.2f} soft={r['soft_cap']}×{r['soft_mult']} "
                f"pnl={float(r['pnl'] or 0):+12.1f} dd={r['dd']}% "
                f"end={r['equity_end']} maxLS={r.get('max_loss_streak')}d"
            )
        lines.append("")
    TXT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
