#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: hybrid bull=short (live-like) / non-bull = s2_m10_ls3f.

Windows: last1y + 2021→now. No intrabar.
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
TREND_PAD = 250 * bt.DAY_MS
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_hybrid_bull_short_ls3f_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (window, label, trend_dir, bull_mode, melt, soft, ls_cap, ls_flat)
VARIANTS = (
    ("last1y", "live_melt17", False, "long", 0.17, 0, 0, False),
    ("last1y", "s2_m10_ls3f", True, "long", 0.10, 2, 3, True),
    ("last1y", "hybrid_bull_short", True, "short", 0.10, 2, 3, True),
    ("2021now", "live_melt17", False, "long", 0.17, 0, 0, False),
    ("2021now", "s2_m10_ls3f", True, "long", 0.10, 2, 3, True),
    ("2021now", "hybrid_bull_short", True, "short", 0.10, 2, 3, True),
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
    _WORKER["t0"] = t0
    _WORKER["last"] = last


def _year_ends(daily: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in daily or []:
        day = str(row.get("day") or "")
        if len(day) >= 4 and day[:4] in {"2021", "2022", "2023", "2024", "2025", "2026"}:
            if row.get("mtm") is not None:
                out[day[:4]] = float(row["mtm"])
    return out


def _job(args: tuple) -> dict:
    window, label, tdir, bull_mode, melt, soft, ls_cap, ls_flat = args
    stamps = _WORKER["stamps"]
    # last1y: only last 365d of this worker panel
    if window == "last1y":
        last = int(stamps[-1])
        cut = int(last - 365 * bt.DAY_MS)
        stamps = [t for t in stamps if t >= cut]
    bt.GATES["min_abs_ret"] = 0.10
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
        trend_dir=bool(tdir),
        board_displace_filter=False,
        trend_bull_mode=str(bull_mode),
        loss_day_streak_cap=int(ls_cap),
        loss_day_streak_flat=bool(ls_flat),
    )
    return {
        "window": window,
        "label": label,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_day_melt": r.get("n_day_melt"),
        "n_loss_streak_flat": r.get("n_loss_streak_flat"),
        "year_end": _year_ends(r.get("daily") or []),
        "range": r.get("range"),
    }


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    gc.collect()
    last = max(max(m) for m in maps0.values() if m)
    t0 = int(FLOOR.timestamp() * 1000)
    # One pool on full 2021→now stamps; last1y jobs slice inside worker.
    n_jobs = len(VARIANTS)
    workers = min(6, max(1, (os.cpu_count() or 8) - 2), n_jobs)
    print(f"jobs={n_jobs} workers={workers} eq0={EQ0} coarse no-intrabar", flush=True)
    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last)
    ) as ex:
        futs = {ex.submit(_job, v): (v[0], v[1]) for v in VARIANTS}
        for fut in as_completed(futs):
            win, lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {win}/{lab}: {e}", flush=True)
                continue
            rows.append(row)
            ye = row.get("year_end") or {}
            print(
                f"{row['window']:7s} {row['label']:20s} "
                f"pnl={row.get('pnl')} dd={row.get('dd')} "
                f"long={row.get('n_enter_long')} "
                f"ye21={ye.get('2021')} ye22={ye.get('2022')} ye24={ye.get('2024')}",
                flush=True,
            )

    # vs live per window
    for win in ("last1y", "2021now"):
        base = next(
            (r for r in rows if r["window"] == win and r["label"] == "live_melt17"),
            None,
        )
        bp = float(base["pnl"]) if base and base.get("pnl") is not None else 0.0
        for r in rows:
            if r["window"] == win:
                r["vs_live_pnl"] = round(float(r.get("pnl") or 0) - bp, 2)

    payload = {
        "eq0": EQ0,
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "compound eq*0.95/8",
                "F pack base + gates",
            ],
            "hybrid_bull_short": [
                "trend_dir ON, bull regime → short only (live-like side)",
                "bear/range still ls3f sides (bear short, range both)",
                "melt10 + softSL≥2 + ls3 flat (same as s2_m10_ls3f)",
            ],
            "approx": ["coarse 1H no intrabar", "no hist Top250 snapshot"],
        },
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "window | label | pnl | dd | long | vs_live | ye21 | ye22 | ye24",
        "-" * 100,
    ]
    order = ["live_melt17", "s2_m10_ls3f", "hybrid_bull_short"]
    for win in ("last1y", "2021now"):
        for lab in order:
            r = next((x for x in rows if x["window"] == win and x["label"] == lab), None)
            if not r:
                continue
            ye = r.get("year_end") or {}
            lines.append(
                f"{win:7s} | {lab:20s} | {r.get('pnl')} | {r.get('dd')} | "
                f"{r.get('n_enter_long')} | {r.get('vs_live_pnl')} | "
                f"{ye.get('2021')} | {ye.get('2022')} | {ye.get('2024')}"
            )
        lines.append("")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(TXT.read_text(encoding="utf-8"), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
