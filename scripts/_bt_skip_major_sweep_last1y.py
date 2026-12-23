#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y sweep: skip entries when major open24 > thr.

Modes: btc / eth / both × thr 3% / 5% + baseline.
Live pack: 8slot hold18 no_window min_abs=0.10, compound eq*0.95/8.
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
JOBS = [
    # baseline reused from prior min_abs>=10% last1y eq3000 (no re-run)
    (0.03, "btc", "btc_gt3"),
    (0.05, "btc", "btc_gt5"),
    (0.03, "eth", "eth_gt3"),
    (0.05, "eth", "eth_gt5"),
    (0.03, "both", "both_gt3"),
    (0.05, "both", "both_gt5"),
]
# From live_minabs_sweep / skip prior: min_abs=10% compound eq3000 last1y
BASELINE = {
    "label": "baseline",
    "skip_thr": 0.0,
    "skip_mode": "off",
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
    "n_skip_major": 0,
    "blew": False,
    "range": "2025-08-21->2026-08-21",
    "from_cache": True,
}
OUT = ROOT / "runs" / "bt_flows" / f"live_skip_major_sweep_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_skip_major_sweep_last1y_eq{int(round(EQ0))}.txt"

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
    thr, mode, label = args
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
        / f"live_skip_{label}_eq{int(round(EQ0))}_daily.csv"
    )
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        skip_major_up=float(thr),
        skip_major_mode=str(mode),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "skip_thr": float(thr),
        "skip_mode": mode,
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
        "n_skip_major": r.get("n_skip_major"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    print(
        "sweep skip_major: btc/eth/both x 3%/5% (baseline CACHED); "
        f"eq0={EQ0} min_abs=10%",
        flush=True,
    )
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

    cpu = os.cpu_count() or 8
    workers = max(
        1, min(int(os.environ.get("BT_WORKERS") or min(6, cpu - 2)), len(JOBS))
    )
    print(f"jobs={len(JOBS)} workers={workers} range={rng}", flush=True)

    rows = [dict(BASELINE)]
    print(
        f"baseline cached pnl={BASELINE['pnl']:+.1f} end={BASELINE['equity_end']} "
        f"(skip re-run)",
        flush=True,
    )
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={row['pnl']:+.1f} end={row['equity_end']} "
                f"dd={row['dd']} ent={row['n_enter']} skip={row['n_skip_major']}",
                flush=True,
            )

    order = {j[2]: i + 1 for i, j in enumerate(JOBS)}
    order["baseline"] = 0
    rows.sort(key=lambda x: order.get(x["label"], 99))
    base = next(x for x in rows if x["label"] == "baseline")
    best = max(rows, key=lambda x: float(x.get("pnl") or -1e18))
    report = {
        "rule": "skip new entries when major open24 > thr (mode=btc|eth|both)",
        "baseline_source": "cached min_abs>=10% last1y eq3000 compound",
        "equity0": EQ0,
        "min_abs_ret": 0.10,
        "range": rng,
        "variants": rows,
        "delta_vs_baseline": {
            r["label"]: {
                "pnl": round(float(r["pnl"] or 0) - float(base["pnl"] or 0), 2),
                "dd_pp": round(float(r["dd"] or 0) - float(base["dd"] or 0), 2),
                "n_enter": int(r["n_enter"] or 0) - int(base["n_enter"] or 0),
            }
            for r in rows
            if r["label"] != "baseline"
        },
        "best_by_pnl": {
            "label": best["label"],
            "pnl": best["pnl"],
            "dd": best["dd"],
            "n_enter": best["n_enter"],
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== last1y skip major sweep (min_abs>=10%, eq3000) ===",
        f"range={rng}",
        f"{'label':>12} {'thr':>5} {'mode':>5} {'pnl':>12} {'dd':>7} "
        f"{'ent':>6} {'skip':>7} {'dPnL':>11}",
    ]
    for r in rows:
        d = float(r["pnl"] or 0) - float(base["pnl"] or 0)
        mark = " <<" if r["label"] == best["label"] else ""
        lines.append(
            f"{r['label']:>12} {r['skip_thr']*100:4.0f}% {r['skip_mode']:>5} "
            f"{float(r['pnl'] or 0):+12.1f} {float(r['dd'] or 0):7.1f} "
            f"{int(r['n_enter'] or 0):6d} {int(r.get('n_skip_major') or 0):7d} "
            f"{d:+11.1f}{mark}"
        )
    lines += [
        "",
        f"BEST pnl: {best['label']} pnl={best['pnl']} dd={best['dd']}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
