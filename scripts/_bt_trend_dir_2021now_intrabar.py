#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Intrabar finalist: 2021→now trend_side ±假上榜, no topup, daily equity CSV.

Parity target: melt17% F pack + trend_dir; drill 30m→15m→5m→1m→30s→1s on dual.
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
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_melt17_trend_dir_2021now_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

VARIANTS = (
    ("trend_side", True, False),
    ("trend_side+f", True, True),
)

_WORKER: dict = {}


def _init(t0: int, last: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = True
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["t0"] = t0


def _job(args: tuple) -> dict:
    label, tdir, disp = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    bt.GATES["min_abs_ret"] = 0.10
    daily = FLOW / f"live_melt17_{label.replace('+', '_')}_2021now_intrabar_eq{int(EQ0)}_daily.csv"
    r = a6.simulate_6slot(
        maps,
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
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        trend_dir=bool(tdir),
        board_displace_filter=bool(disp),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "trend_dir": tdir,
        "displace": disp,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_skip_displace": r.get("n_skip_displace"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_day_melt": r.get("n_day_melt"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "blew_day": r.get("blew_day"),
        "n_hours_by_regime": r.get("n_hours_by_regime"),
        "n_enter_by_regime": r.get("n_enter_by_regime"),
        "range": r.get("range"),
        "daily_csv": str(daily),
    }


def main() -> int:
    t_floor = int(FLOOR.timestamp() * 1000)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = max(t_floor, int(stamps_all[0]))
    del maps, stamps_all
    gc.collect()

    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    jobs = list(VARIANTS)
    # Sequential safer for RAM on full-history intrabar; override with BT_WORKERS=2
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 1), len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} "
        f"eq0={EQ0} melt={MELT:.0%} topup=0 INTRABAR",
        flush=True,
    )

    FLOW.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(int(t0), int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row.get('pnl') or 0):+.1f} "
                f"end={row.get('equity_end')} dd={row.get('dd')}% "
                f"win={row.get('win_exit_pct')}% ent={row.get('n_enter')} "
                f"longE={row.get('n_enter_long')} ib={row.get('n_intrabar')} "
                f"fb={row.get('n_intrabar_fallback')} daily={row.get('daily_csv')}",
                flush=True,
            )

    by = {r["label"]: r for r in rows}
    ranked = sorted(
        rows,
        key=lambda r: (
            float(r.get("win_exit_pct") or 0),
            float(r.get("pnl") or 0),
        ),
        reverse=True,
    )
    best = ranked[0]["label"] if ranked else ""

    # coarse compare if present
    coarse_path = FLOW / f"live_melt17_trend_dir_2021now_coarse_eq{int(EQ0)}.json"
    coarse = {}
    if coarse_path.exists():
        try:
            coarse = json.loads(coarse_path.read_text(encoding="utf-8")).get("by_label") or {}
        except Exception:
            coarse = {}

    for label, r in by.items():
        c = coarse.get(label) or {}
        if c:
            r["vs_coarse_pnl"] = round(
                float(r.get("pnl") or 0) - float(c.get("pnl") or 0), 2
            )

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g} NO topup",
        "parity": {
            "aligned": (
                "8slot anytime TP3/SL10 hold18 melt17% block; "
                "trend_dir bull=long/bear=short/range=half; "
                "intrabar drill short+long; compound no topup"
            ),
            "approx": "no historical ticker Top250 → full-universe open24+min_vol",
            "window": "user 2021-01-01 → panel last (not r12)",
            "intrabar": "30m→15m→5m→1m then 30s→1s; dual→SL conservative",
        },
        "range": rng,
        "best_by_win": best,
        "by_label": by,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== 2021→now trend_dir INTRABAR finalist (eq0={EQ0}, no topup) ===",
        f"range: {rng}",
        "",
        f"{'label':>14} {'win%':>7} {'pnl':>12} {'end':>12} {'dd%':>7} "
        f"{'ent':>7} {'longE':>6} {'ib':>7} {'vs_coarse':>10}",
    ]
    for label, _, _ in VARIANTS:
        r = by[label]
        mark = " <<" if label == best else ""
        lines.append(
            f"{label:>14} {float(r.get('win_exit_pct') or 0):6.1f}% "
            f"{float(r.get('pnl') or 0):+12.1f} {float(r.get('equity_end') or 0):12.1f} "
            f"{float(r.get('dd') or 0):7.1f} {int(r.get('n_enter') or 0):7d} "
            f"{int(r.get('n_enter_long') or 0):6d} {int(r.get('n_intrabar') or 0):7d} "
            f"{float(r.get('vs_coarse_pnl') or 0):+10.1f}{mark}"
        )
        lines.append(f"  daily: {r.get('daily_csv')}")
    lines.append("")
    lines.append(f"best_by_win%: {best}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
