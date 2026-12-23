#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: consecutive SL (no TP between) -> cool 12h/24h, 6-slot vs 8-slot.

Pack: anytime, TP3/SL10, hold18, no window, min_abs>=10%, deny/cool OFF,
SL inst cool 1h, compound eq*0.95/n_slots.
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
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 3000)
BASELINES = {
    6: {
        "label": "baseline",
        "slots": 6,
        "consec_sl_cap": 0,
        "consec_sl_cool_h": 0.0,
        "pnl": 613139.44,
        "equity_end": 616139.44,
        "ret_pct": 20437.98,
        "dd": 99.75,
        "min_eq": 64.48,
        "n_enter": 8969,
        "n_tp": 7149,
        "n_sl": 1320,
        "n_maxhold": 495,
        "win_exit_pct": 80.4,
        "n_skip_consec": 0,
        "blew": False,
        "range": "2025-08-21->2026-08-21",
        "cached": True,
    },
    8: {
        "label": "baseline",
        "slots": 8,
        "consec_sl_cap": 0,
        "consec_sl_cool_h": 0.0,
        "pnl": 844351.97,
        "equity_end": 847351.97,
        "ret_pct": 28145.07,
        "dd": 97.93,
        "min_eq": 339.45,
        "n_enter": 9273,
        "n_tp": 7394,
        "n_sl": 1361,
        "n_maxhold": 513,
        "win_exit_pct": 80.5,
        "n_skip_consec": 0,
        "blew": False,
        "range": "2025-08-21->2026-08-21",
        "cached": True,
    },
}
RULES = (
    (3, 12.0, "sl3_cool12h"),
    (3, 24.0, "sl3_cool24h"),
    (4, 12.0, "sl4_cool12h"),
    (4, 24.0, "sl4_cool24h"),
)
OUT = ROOT / "runs" / "bt_flows" / f"live_consec_sl_cool_6v8_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_consec_sl_cool_6v8_last1y_eq{int(round(EQ0))}.txt"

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
    maps = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _job(args: tuple) -> dict:
    slots, cap, cool_h, label = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    bt.GATES["min_abs_ret"] = 0.10
    daily = (
        ROOT
        / "runs"
        / "bt_flows"
        / f"live_{slots}slot_consec_{label}_eq{int(round(EQ0))}_daily.csv"
    )
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        eq0=EQ0,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=int(slots),
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        consec_sl_cap=int(cap),
        consec_sl_cool_h=float(cool_h),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "slots": int(slots),
        "consec_sl_cap": int(cap),
        "consec_sl_cool_h": float(cool_h),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_skip_consec": r.get("n_skip_consec"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "cached": False,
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

    jobs = [
        (slots, cap, cool_h, label)
        for slots in (6, 8)
        for cap, cool_h, label in RULES
    ]
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 6), len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} eq0={EQ0} "
        f"baselines=cached(6+8)",
        flush=True,
    )
    print(
        "rule: consecutive SL exits (no TP between) >= cap -> no new entries cool_h",
        flush=True,
    )

    rows: list[dict] = []
    for slots in (6, 8):
        rows.append(dict(BASELINES[slots]))

    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['slots']}slot {row['label']}: pnl={row['pnl']:+.1f} "
                f"dd={row['dd']} ent={row['n_enter']} skip={row['n_skip_consec']}",
                flush=True,
            )

    by_slots: dict[int, list[dict]] = {6: [], 8: []}
    for r in rows:
        by_slots[int(r["slots"])].append(r)
    for slots in (6, 8):
        order = {
            "baseline": 0,
            "sl3_cool12h": 1,
            "sl3_cool24h": 2,
            "sl4_cool12h": 3,
            "sl4_cool24h": 4,
        }
        by_slots[slots].sort(key=lambda x: order.get(x["label"], 9))

    report = {
        "rule": "consecutive SL (no TP between) >= cap -> timed entry cool",
        "equity0": EQ0,
        "min_abs_ret": 0.10,
        "range": rng,
        "6slot": by_slots[6],
        "8slot": by_slots[8],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== last1y consecutive-SL cool: 6-slot vs 8-slot (eq3000 compound) ===",
        "rule: N SL in a row (no TP between) -> stop entries cool_h",
        f"range={rng} eq0={EQ0}",
        "",
    ]
    for slots in (6, 8):
        base = by_slots[slots][0]
        lines.append(f"--- {slots}-slot (baseline pnl={float(base['pnl']):+.1f}) ---")
        lines.append(
            f"{'label':>12} {'cap':>4} {'cool':>5} {'pnl':>12} {'dd':>7} "
            f"{'ent':>6} {'skipC':>7} {'dPnL':>10}"
        )
        for r in by_slots[slots]:
            d = float(r["pnl"] or 0) - float(base["pnl"] or 0)
            mark = " <<" if r["label"] == "baseline" else ""
            lines.append(
                f"{r['label']:>12} {int(r.get('consec_sl_cap') or 0):4d} "
                f"{float(r.get('consec_sl_cool_h') or 0):5.0f}h "
                f"{float(r['pnl'] or 0):+12.1f} {float(r['dd'] or 0):7.1f} "
                f"{int(r['n_enter'] or 0):6d} "
                f"{int(r.get('n_skip_consec') or 0):7d} {d:+10.1f}{mark}"
            )
        best = max(
            (r for r in by_slots[slots] if r["label"] != "baseline"),
            key=lambda x: float(x["pnl"] or 0),
            default=base,
        )
        if best["label"] != "baseline":
            lines.append(
                f"BEST {slots}slot: {best['label']} pnl={best['pnl']} dd={best['dd']}"
            )
        lines.append("")

    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
