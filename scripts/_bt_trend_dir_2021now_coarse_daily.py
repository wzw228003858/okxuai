#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2021→now coarse trend_side ±f, no topup, write daily equity CSV only."""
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
MELT = 0.17
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_melt17_trend_dir_2021now_coarse_daily_eq{int(EQ0)}.json"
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
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _job(args: tuple) -> dict:
    label, tdir, disp = args
    tag = label.replace("+", "_")
    daily = FLOW / f"live_melt17_{tag}_2021now_coarse_eq{int(EQ0)}_daily.csv"
    bt.GATES["min_abs_ret"] = 0.10
    stamps = _WORKER["stamps"]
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
        daily_path=daily,
        intrabar=None,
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
    return {
        "label": label,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_skip_displace": r.get("n_skip_displace"),
        "blew": r.get("blew"),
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
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 2), len(jobs)))
    print(f"jobs={len(jobs)} workers={workers} range={rng} coarse daily CSV", flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    rows = []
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
                f"daily={row['daily_csv']}",
                flush=True,
            )
    report = {
        "parity": "COARSE no intrabar; 2021→now; no topup; trend_dir ±假上榜; daily equity CSV",
        "range": rng,
        "by_label": {r["label"]: r for r in rows},
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"=== coarse daily equity {rng} ==="]
    for r in sorted(rows, key=lambda x: x["label"]):
        lines.append(
            f"{r['label']}: pnl={float(r.get('pnl') or 0):+.1f} end={r.get('equity_end')} "
            f"dd={r.get('dd')}% → {r['daily_csv']}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
