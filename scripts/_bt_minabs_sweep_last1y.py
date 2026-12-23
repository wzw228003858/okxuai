#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y sweep min_abs_ret — find best paper PnL.

Live pack: anytime 8slot TP3/SL10 hold18 no_window, deny/cool OFF,
SL cool 1h, compound eq*0.95/8. Window: last 1y only.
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
# percent points → fraction
THRS = tuple(
    float(x) / 100.0
    for x in (os.environ.get("BT_MINABS_SWEEP") or "3,5,6,7,8,9,10,12,15,20").split(",")
    if str(x).strip()
)
OUT = ROOT / "runs" / "bt_flows" / f"live_minabs_sweep_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_minabs_sweep_last1y_eq{int(round(EQ0))}.txt"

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


def _job(min_abs: float) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    bt.GATES["min_abs_ret"] = float(min_abs)
    tag = f"eq{int(round(EQ0))}_minabs{int(round(min_abs * 100)):02d}"
    daily = ROOT / "runs" / "bt_flows" / f"live_8slot_hold18_last1y_{tag}_daily.csv"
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
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "min_abs_ret": float(min_abs),
        "min_abs_pct": round(float(min_abs) * 100, 1),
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

    jobs = sorted(set(THRS))
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(6, cpu - 2)), len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} eq0={EQ0} "
        f"thrs%={[round(x*100,1) for x in jobs]}",
        flush=True,
    )
    print(
        "parity: full 1H universe; 8slot/hold18/no_window; TP3/SL10; "
        "SL cool 1h; deny/cool OFF; compound; sweep min_abs_ret only",
        flush=True,
    )

    rows = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, m): m for m in jobs}
        for fut in as_completed(futs):
            m = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"DONE min_abs={m*100:.0f}% pnl={row['pnl']:+.1f} "
                f"end={row['equity_end']} dd={row['dd']} ent={row['n_enter']}",
                flush=True,
            )

    rows.sort(key=lambda x: float(x["min_abs_ret"]))
    best = max(rows, key=lambda x: float(x.get("pnl") or -1e18))
    report = {
        "equity0": EQ0,
        "range": rng,
        "sweep": "min_abs_ret",
        "variants": rows,
        "best_by_pnl": {
            "min_abs_pct": best["min_abs_pct"],
            "pnl": best["pnl"],
            "equity_end": best["equity_end"],
            "dd": best["dd"],
            "n_enter": best["n_enter"],
        },
        "note": "Paper compound last1y; high DD typical — rank by pnl only as requested",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== last1y min_abs_ret sweep (live 8slot pack, compound) ===",
        f"range={rng} eq0={EQ0}",
        f"{'min%':>6} {'pnl':>12} {'end':>12} {'ret%':>10} {'dd':>7} "
        f"{'ent':>6} {'tp':>5} {'sl':>5} {'mh':>4}",
    ]
    for r in rows:
        mark = " <<" if r["min_abs_pct"] == best["min_abs_pct"] else ""
        lines.append(
            f"{r['min_abs_pct']:5.0f}% {float(r['pnl'] or 0):+12.1f} "
            f"{float(r['equity_end'] or 0):12.1f} {float(r['ret_pct'] or 0):10.1f} "
            f"{float(r['dd'] or 0):7.1f} {int(r['n_enter'] or 0):6d} "
            f"{int(r['n_tp'] or 0):5d} {int(r['n_sl'] or 0):5d} "
            f"{int(r['n_maxhold'] or 0):4d}{mark}"
        )
    lines += [
        "",
        f"BEST pnl: min_abs>={best['min_abs_pct']}%  "
        f"pnl={best['pnl']} end={best['equity_end']} dd={best['dd']}",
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
