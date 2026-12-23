#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: tighten loss-streak gates on s2_m10 (ls3/4/5 + flat + soft)."""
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
OUT = FLOW / f"live_s2_m10_ls_tighten_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# label, ls_cap, flat, soft_from
VARIANTS = (
    ("s2_m10", 0, False, 0),
    ("s2_m10_ls5", 5, False, 0),
    ("s2_m10_ls5f", 5, True, 0),
    ("s2_m10_ls4", 4, False, 0),
    ("s2_m10_ls4f", 4, True, 0),
    ("s2_m10_ls3", 3, False, 0),
    ("s2_m10_ls3f", 3, True, 0),
    ("s2_m10_ls5_s2", 5, False, 2),  # soft size after 2 loss days, block at 5
    ("s2_m10_ls4_s2", 4, False, 2),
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
        if len(day) >= 4 and day[:4] in {"2021", "2022", "2023", "2024", "2025", "2026"}:
            if row.get("mtm") is not None:
                out[day[:4]] = float(row["mtm"])
    return out


def _max_loss_streak(daily: list[dict]) -> dict:
    best_n = 0
    best_loss = 0.0
    best_a = best_b = ""
    n_ge5 = n_ge6 = 0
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
        if n >= 5:
            n_ge5 += 1
        if n >= 6:
            n_ge6 += 1
        if n > best_n or (n == best_n and loss < best_loss):
            best_n, best_loss = n, loss
            best_a = str(rows[i].get("day") or "")
            best_b = str(rows[j - 1].get("day") or "")
        i = j
    return {
        "max_loss_streak": best_n,
        "max_loss_streak_pnl": round(best_loss, 1),
        "max_loss_streak_range": f"{best_a}..{best_b}" if best_a else "",
        "n_streak_ge5": n_ge5,
        "n_streak_ge6": n_ge6,
    }


def _job(args: tuple) -> dict:
    label, ls_cap, flat, soft_from = args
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
        daily_loss_frac=0.10,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_soft_cap=2,
        daily_sl_soft_mult=0.5,
        trend_dir=True,
        board_displace_filter=False,
        loss_day_streak_cap=int(ls_cap),
        loss_day_streak_flat=bool(flat),
        loss_day_soft_from=int(soft_from),
    )
    daily = r.get("daily") or []
    return {
        "label": label,
        "ls_cap": ls_cap,
        "flat": flat,
        "soft_from": soft_from,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_skip_loss_streak": r.get("n_skip_loss_streak"),
        "n_loss_streak_flat": r.get("n_loss_streak_flat"),
        "n_enter_loss_soft": r.get("n_enter_loss_soft"),
        "year_end": _year_ends(daily),
        **_max_loss_streak(daily),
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
    workers = min(8, max(1, (os.cpu_count() or 8) - 2), n_jobs)
    print(f"jobs={n_jobs} workers={workers} eq0={EQ0}", flush=True)
    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last)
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
                f"{row['label']:16s} dd={row.get('dd')} pnl={row.get('pnl')} "
                f"maxLS={row.get('max_loss_streak')}d ge5={row.get('n_streak_ge5')} "
                f"ye21={ye.get('2021')} ye22={ye.get('2022')} ye24={ye.get('2024')}",
                flush=True,
            )
    rows.sort(key=lambda x: (float(x.get("dd") or 99), -float(x.get("pnl") or -1e99)))
    OUT.write_text(
        json.dumps(
            {
                "eq0": EQ0,
                "parity": {
                    "aligned": ["full universe", "compound", "s2_m10 + ls variants"],
                    "approx": ["coarse 1H no intrabar"],
                },
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    lines = [
        "label | dd | pnl | maxLoss | ge5 | ye21 | ye22 | ye23 | ye24",
        "-" * 100,
    ]
    for r in rows:
        ye = r.get("year_end") or {}
        lines.append(
            f"{r['label']:16s} | {r.get('dd')} | {r.get('pnl')} | "
            f"{r.get('max_loss_streak')}d | {r.get('n_streak_ge5')} | "
            f"{ye.get('2021')} | {ye.get('2022')} | {ye.get('2023')} | {ye.get('2024')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(TXT.read_text(encoding="utf-8"), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
