#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse screen: consecutive SL cool (keep vs flat), 6-slot vs 8-slot.

FAST / non-parity: intrabar=None (1H SL-before-TP conservative).
Use for direction only; confirm finalists with full intrabar last1y.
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
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 3000)
RULES = (
    (0, 0.0, False, "baseline"),
    (3, 12.0, False, "sl3_12h_keep"),
    (3, 12.0, True, "sl3_12h_flat"),
    (3, 24.0, False, "sl3_24h_keep"),
    (3, 24.0, True, "sl3_24h_flat"),
    (4, 12.0, False, "sl4_12h_keep"),
    (4, 12.0, True, "sl4_12h_flat"),
    (4, 24.0, False, "sl4_24h_keep"),
    (4, 24.0, True, "sl4_24h_flat"),
)
OUT = ROOT / "runs" / "bt_flows" / f"live_consec_sl_coarse_6v8_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_consec_sl_coarse_6v8_eq{int(round(EQ0))}.txt"

_WORKER: dict = {}


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    _WORKER["maps"] = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    _WORKER["stamps"] = [
        t
        for t in ob._all_hour_stamps(_WORKER["maps"])
        if keep_ms <= t <= last_ms
    ]


def _job(args: tuple) -> dict:
    slots, cap, cool_h, flat, label = args
    bt.GATES["min_abs_ret"] = 0.10
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        set(),
        cool=False,
        eq0=EQ0,
        t0=int(_WORKER["stamps"][0]),
        t1=int(_WORKER["stamps"][-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=int(slots),
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=None,
        topup_floor=0.0,
        keep_trades=False,
        consec_sl_cap=int(cap),
        consec_sl_cool_h=float(cool_h),
        consec_sl_flat=bool(flat),
    )
    return {
        "label": label,
        "slots": int(slots),
        "consec_sl_cap": int(cap),
        "consec_sl_cool_h": float(cool_h),
        "consec_sl_flat": bool(flat),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "n_enter": r.get("n_enter"),
        "n_sl": r.get("n_sl"),
        "n_skip_consec": r.get("n_skip_consec"),
        "n_consec_flat": r.get("n_consec_flat"),
        "n_flat_legs": r.get("n_flat_legs"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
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

    jobs = [(slots, cap, cool_h, flat, label) for slots in (6, 8) for cap, cool_h, flat, label in RULES]
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 6), len(jobs)))
    print(
        f"COARSE jobs={len(jobs)} workers={workers} range={rng} eq0={EQ0} intrabar=OFF",
        flush=True,
    )
    print(
        "rule: N consecutive SL (no TP between) -> cool_h; flat=all close vs keep",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['slots']}s {row['label']}: pnl={row['pnl']:+.0f} "
                f"dd={row['dd']:.1f} flat={row['n_consec_flat']} skip={row['n_skip_consec']}",
                flush=True,
            )

    by_slots: dict[int, list[dict]] = {6: [], 8: []}
    for r in rows:
        by_slots[int(r["slots"])].append(r)
    order = {x[3]: i for i, x in enumerate(RULES)}
    for slots in (6, 8):
        by_slots[slots].sort(key=lambda x: order.get(x["label"], 99))

    report = {
        "mode": "coarse_1H_no_intrabar",
        "note": "direction only; confirm with full intrabar before live",
        "equity0": EQ0,
        "min_abs_ret": 0.10,
        "range": rng,
        "6slot": by_slots[6],
        "8slot": by_slots[8],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== COARSE consecutive-SL cool (1H approx, eq3000) ===",
        "N SL in a row (no TP) -> stop entries cool_h; flat=also close all legs",
        f"range={rng}  **NOT parity — screen only**",
        "",
    ]
    for slots in (6, 8):
        base = next(x for x in by_slots[slots] if x["label"] == "baseline")
        lines.append(f"--- {slots}-slot baseline pnl={float(base['pnl']):+.0f} dd={base['dd']:.1f} ---")
        lines.append(
            f"{'label':>14} {'flat':>5} {'pnl':>10} {'dd':>7} {'ent':>6} "
            f"{'skip':>6} {'#flat':>5} {'dPnL':>9}"
        )
        for r in by_slots[slots]:
            d = float(r["pnl"] or 0) - float(base["pnl"] or 0)
            flat_s = "Y" if r.get("consec_sl_flat") else "N"
            mark = " <<" if r["label"] == "baseline" else ""
            lines.append(
                f"{r['label']:>14} {flat_s:>5} {float(r['pnl'] or 0):+10.0f} "
                f"{float(r['dd'] or 0):7.1f} {int(r['n_enter'] or 0):6d} "
                f"{int(r.get('n_skip_consec') or 0):6d} "
                f"{int(r.get('n_consec_flat') or 0):5d} {d:+9.0f}{mark}"
            )
        best = max(
            (x for x in by_slots[slots] if x["label"] != "baseline"),
            key=lambda x: (float(x["pnl"] or 0), -float(x["dd"] or 0)),
        )
        lines.append(f"BEST coarse {slots}s: {best['label']} pnl={best['pnl']} dd={best['dd']}")
        lines.append("")

    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
