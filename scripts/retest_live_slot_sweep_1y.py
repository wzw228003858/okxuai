#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y max_slots sweep — few workers, trim 1H+1m to ~370d."""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_slot_sweep_last1y.json"
TXT = ROOT / "runs" / "bt_flows" / "live_slot_sweep_last1y.txt"
DENY: set[str] = set()
SLOTS = (1, 2, 3, 4, 5, 6, 7, 8, 10)

_WORKER: dict = {}


def _trim_maps(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init_worker(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    maps = _trim_maps(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, http_workers=1
    )


def _run(slots: int, t0: int, t1: int) -> dict:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        DENY,
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=int(slots),
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
    )
    return {
        "slots": slots,
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_poll_fill": r.get("n_poll_fill"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _workers() -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    return max(1, min(3, cpu - 2))


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    keep = last - 370 * bt.DAY_MS
    cut = last - 365 * bt.DAY_MS
    t1 = last + 1
    jobs = list(SLOTS)
    n_w = min(_workers(), len(jobs))
    print(
        f"slot sweep last1y | jobs={len(jobs)} workers={n_w} "
        f"slots={list(SLOTS)} (trim 1H+1m ~370d)",
        flush=True,
    )
    del panel, maps, stamps
    rows: dict[int, dict] = {}
    done = 0
    with ProcessPoolExecutor(
        max_workers=n_w,
        initializer=_init_worker,
        initargs=(keep, last),
        max_tasks_per_child=3,
    ) as ex:
        futs = {ex.submit(_run, n, cut, t1): n for n in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows[int(row["slots"])] = row
            done += 1
            print(
                f"  progress {done}/{len(jobs)} slots={row['slots']} "
                f"pnl={row['pnl']:+.1f} ret={row['ret_pct']:+.1f}% "
                f"dd={row['dd']} min_eq={row['min_eq']} ent={row['n_enter']}",
                flush=True,
            )
    ordered = [rows[n] for n in SLOTS]
    best = max(ordered, key=lambda x: (float(x["pnl"] or -1e99), -float(x["dd"] or 0)))
    lines = [
        "近1年仓位扫描 · 1m影线触价 · 本小时可补 · 复利eq*0.95/n 种子500",
        f"workers={n_w}",
        "",
    ]
    for row in ordered:
        line = (
            f"slots={row['slots']:2d} pnl={row['pnl']:+12.1f} "
            f"ret={row['ret_pct']:+8.1f}% dd={row['dd']:6.1f} "
            f"min_eq={row['min_eq']:8.1f} ent={row['n_enter']:5d} "
            f"tp/sl={row['n_tp']}/{row['n_sl']} win={row['win_exit_pct']}"
        )
        print(line, flush=True)
        lines.append(line)
    verdict = (
        f"best slots={best['slots']} pnl={best['pnl']:+.1f} "
        f"ret={best['ret_pct']:+.1f}% dd={best['dd']} min_eq={best['min_eq']}"
    )
    print(verdict, flush=True)
    lines.extend(["", verdict])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {"parity": "last1y 1m wick compound", "best": best, "rows": ordered},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
