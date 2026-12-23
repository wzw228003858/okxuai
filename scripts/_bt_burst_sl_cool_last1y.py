#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: after N SLs in rolling 24h, cool 12h/24h (no new entries).

N = ceil(mean daily SL) from live min_abs≥10% last1y ≈ 4.
Live pack: 8slot hold18 no_window, min_abs=0.10, compound eq*0.95/8.
"""
from __future__ import annotations

import gc
import json
import math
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
# From eq3000_minabs10 last1y daily: mean SL/day ≈ 3.72 → exceed at 4
BURST_CAP = int(os.environ.get("BT_BURST_SL_CAP") or 4)
JOBS = (
    (0, 0.0, "baseline"),
    (BURST_CAP, 12.0, "cool12h"),
    (BURST_CAP, 24.0, "cool24h"),
)
OUT = ROOT / "runs" / "bt_flows" / f"live_burst_sl_cool_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_burst_sl_cool_last1y_eq{int(round(EQ0))}.txt"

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
    cap, cool_h, label = args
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
        / f"live_burst_{label}_eq{int(round(EQ0))}_daily.csv"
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
        burst_sl_cap=int(cap),
        burst_sl_cool_h=float(cool_h),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "burst_sl_cap": int(cap),
        "burst_sl_cool_h": float(cool_h),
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
        "n_skip_burst": r.get("n_skip_burst"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    # mean SL from prior minabs10 run
    mean_sl = 3.72
    thr = int(math.ceil(mean_sl))  # 4 = exceed average
    print(
        f"avg daily SL (min_abs>=10% last1y)~{mean_sl:.2f} -> "
        f"burst_cap={BURST_CAP} in rolling 24h (ceil avg)",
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

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 3), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} "
        f"min_abs=10% pack=8slot/hold18",
        flush=True,
    )

    rows = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={row['pnl']:+.1f} end={row['equity_end']} "
                f"dd={row['dd']} ent={row['n_enter']} skip_burst={row['n_skip_burst']}",
                flush=True,
            )

    order = {"baseline": 0, "cool12h": 1, "cool24h": 2}
    rows.sort(key=lambda x: order.get(x["label"], 9))
    base = next(x for x in rows if x["label"] == "baseline")
    report = {
        "avg_daily_sl_minabs10": mean_sl,
        "burst_sl_cap": BURST_CAP,
        "rule": (
            f"rolling 24h SL count >= {BURST_CAP} → no new entries for "
            "cool_h from that SL time (not calendar day)"
        ),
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
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== last1y burst-SL cool rolling24h (min_abs>=10%, eq3000 compound) ===",
        f"avg daily SL~{mean_sl:.2f} -> cap={BURST_CAP} in rolling 24h then cool",
        f"range={rng} eq0={EQ0}",
        f"{'label':>10} {'pnl':>12} {'end':>12} {'dd':>7} {'ent':>6} "
        f"{'sl':>5} {'skipB':>7} {'dPnL':>10}",
    ]
    for r in rows:
        d = float(r["pnl"] or 0) - float(base["pnl"] or 0)
        lines.append(
            f"{r['label']:>10} {float(r['pnl'] or 0):+12.1f} "
            f"{float(r['equity_end'] or 0):12.1f} {float(r['dd'] or 0):7.1f} "
            f"{int(r['n_enter'] or 0):6d} {int(r['n_sl'] or 0):5d} "
            f"{int(r.get('n_skip_burst') or 0):7d} {d:+10.1f}"
        )
    lines += ["", f"wrote {OUT}"]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
