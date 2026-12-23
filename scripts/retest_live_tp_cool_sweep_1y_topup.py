#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y TP same-inst cooldown vs immediate refill. Day-end topup to 500."""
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

OUT = ROOT / "runs" / "bt_flows" / "live_tp_cool_sweep_last1y_topup500.json"
TXT = ROOT / "runs" / "bt_flows" / "live_tp_cool_sweep_last1y_topup500.txt"
DENY: set[str] = set()
TOPUP = 500.0
# (label, tp_reentry, tp_cool_h)
MODES = (
    ("immediate", "immediate", 0.0),
    ("1h", "cool", 1.0),
    ("2h", "cool", 2.0),
    ("4h", "cool", 4.0),
    ("8h", "cool", 8.0),
    ("12h", "cool", 12.0),
    ("24h", "cool", 24.0),
)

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


def _run(label: str, mode: str, tp_h: float, t0: int, t1: int) -> dict:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        DENY,
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry=mode,
        tp_cool_h=float(tp_h),
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
        topup_floor=TOPUP,
    )
    return {
        "label": label,
        "tp_reentry": mode,
        "tp_cool_h": tp_h,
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
        "n_skip_tp_reentry": r.get("n_skip_tp_reentry"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_topup": r.get("n_topup"),
        "topup_sum": r.get("topup_sum"),
        "capital_in": r.get("capital_in"),
        "fund_pnl": r.get("fund_pnl"),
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
    n_w = min(_workers(), len(MODES))
    print(
        f"last1y TP-cool vs immediate | topup500 | 6slot TP3/SL10 | "
        f"jobs={len(MODES)} workers={n_w} modes={[m[0] for m in MODES]}",
        flush=True,
    )
    del panel, maps, stamps
    rows: dict[str, dict] = {}
    done = 0
    with ProcessPoolExecutor(
        max_workers=n_w,
        initializer=_init_worker,
        initargs=(keep, last),
        max_tasks_per_child=3,
    ) as ex:
        futs = {
            ex.submit(_run, lab, mode, h, cut, t1): lab for lab, mode, h in MODES
        }
        for fut in as_completed(futs):
            row = fut.result()
            rows[row["label"]] = row
            done += 1
            print(
                f"  progress {done}/{len(MODES)} {row['label']} "
                f"pnl={row['pnl']:+.1f} topup={row['topup_sum']:.1f} "
                f"end={row['equity_end']:.1f} ent={row['n_enter']} "
                f"skip_tp={row['n_skip_tp_reentry']}",
                flush=True,
            )
    ordered = [rows[lab] for lab, _, _ in MODES]
    best = max(ordered, key=lambda x: (float(x["pnl"] or -1e99), -float(x["dd"] or 0)))
    lines = [
        "近1年止盈同币冷却 vs 立即再开 · 日终补到500 · 6仓复利",
        "",
    ]
    for row in ordered:
        line = (
            f"{row['label']:10s} pnl={row['pnl']:+12.1f} end={row['equity_end']:12.1f} "
            f"topup={row['topup_sum']:8.1f} dd={row['dd']:6.1f} "
            f"ent={row['n_enter']:5d} tp/sl={row['n_tp']}/{row['n_sl']} "
            f"skip_tp={row['n_skip_tp_reentry']}"
        )
        print(line, flush=True)
        lines.append(line)
    verdict = (
        f"best {best['label']} pnl={best['pnl']:+.1f} end={best['equity_end']:.1f} "
        f"vs immediate pnl={rows['immediate']['pnl']:+.1f}"
    )
    print(verdict, flush=True)
    lines.extend(["", verdict])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "parity": "last1y 6slot 1m wick compound + day-end topup-to-500",
                "topup_floor": TOPUP,
                "best": best,
                "rows": ordered,
            },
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
