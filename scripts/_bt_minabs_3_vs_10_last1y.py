#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: min_abs_ret 3% (live) vs 10% (skip mild losers like -9%).

Live pack: anytime 8slot, TP3/SL10, hold18, no window, deny/cool OFF,
SL cool 1h, compound eq*0.95/8. Window: last 1y only (user asked).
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
EQ0 = float(os.environ.get("BT_EQ0") or 500)
# 0.03 = live; 0.10 = require drop ≥10% (e.g. -9% skipped)
JOBS = (0.03, 0.10)
OUT = ROOT / "runs" / "bt_flows" / f"live_minabs_3_vs_10_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_minabs_3_vs_10_last1y_eq{int(round(EQ0))}.txt"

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
    _WORKER["t0"] = keep_ms
    _WORKER["t1"] = last_ms


def _job(min_abs: float) -> dict:
    import copy

    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    # isolate GATES per process job
    bt.GATES["min_abs_ret"] = float(min_abs)
    tag = f"eq{int(round(EQ0))}_minabs{int(round(min_abs * 100)):02d}"
    daily = (
        ROOT
        / "runs"
        / "bt_flows"
        / f"live_8slot_hold18_last1y_{tag}_daily.csv"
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
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "min_abs_ret": min_abs,
        "label": f"|open24|≥{min_abs*100:.0f}% (skip milder losers)",
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": round(100.0 * float(r.get("pnl") or 0) / EQ0, 2),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_skip_vol": r.get("n_skip_vol"),
        "blew": r.get("blew"),
        "blew_day": r.get("blew_day"),
        "range": r.get("range"),
        "daily_path": str(daily),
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

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 2), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} eq0={EQ0} "
        f"pack=8slot/hold18/no_window compound",
        flush=True,
    )
    print(
        "parity: universe=full 1H; open24 Top250+gate; TP3/SL10; "
        "SL cool 1h; deny/cool OFF; compare only min_abs_ret 3% vs 10%",
        flush=True,
    )

    rows = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, int(last)),
    ) as ex:
        futs = {ex.submit(_job, m): m for m in JOBS}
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
    base = rows[0]
    test = rows[-1] if len(rows) > 1 else rows[0]
    delta = {
        "pnl": round(float(test["pnl"] or 0) - float(base["pnl"] or 0), 2),
        "dd_pp": round(float(test["dd"] or 0) - float(base["dd"] or 0), 2),
        "n_enter": int(test["n_enter"] or 0) - int(base["n_enter"] or 0),
        "better_pnl": float(test["pnl"] or 0) > float(base["pnl"] or 0),
    }
    report = {
        "question": "Require |open24|≥10% (skip -9% etc.) better than live 3% on last1y?",
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H universe",
                "anytime 8slot Top3→gate",
                "TP3% SL10% hold≤18h no entry window",
                "deny OFF past5 cool OFF SL inst cool 1h",
                "compound eq*0.95/8",
            ],
            "diff_only": "min_abs_ret 0.03 vs 0.10",
            "window": "last 1y only (user asked)",
        },
        "equity0": EQ0,
        "range": rng,
        "variants": rows,
        "delta_10_minus_3": delta,
        "verdict": (
            "min_abs 10% 纸面更好"
            if delta["better_pnl"]
            else "min_abs 10% 未提升纸面收益（或更差）"
        ),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== last1y min_abs_ret 3% vs 10% (live 8slot pack, compound) ===",
        f"range={rng} eq0={EQ0}",
        f"{'min_abs':>8} {'pnl':>10} {'end':>10} {'ret%':>8} {'dd':>7} "
        f"{'ent':>6} {'tp':>5} {'sl':>5} {'mh':>4} blew",
    ]
    for r in rows:
        lines.append(
            f"{r['min_abs_ret']*100:7.0f}% {float(r['pnl'] or 0):+10.1f} "
            f"{float(r['equity_end'] or 0):10.1f} {float(r['ret_pct'] or 0):8.1f} "
            f"{float(r['dd'] or 0):7.1f} {int(r['n_enter'] or 0):6d} "
            f"{int(r['n_tp'] or 0):5d} {int(r['n_sl'] or 0):5d} "
            f"{int(r['n_maxhold'] or 0):4d} {r.get('blew')}"
        )
    lines += [
        "",
        f"delta (10% - 3%): pnl={delta['pnl']:+.1f} dd_pp={delta['dd_pp']:+.1f} "
        f"ent={delta['n_enter']:+d}",
        f"VERDICT: {report['verdict']}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        print("\n".join(lines).encode("utf-8", errors="replace").decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
