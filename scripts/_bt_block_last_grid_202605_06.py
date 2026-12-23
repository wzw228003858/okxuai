#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 grid: May+Jun 2026 × 整点前停开 5/6/7/8 分钟 (8 jobs).

Rule: entry_block_last_sec — no new entries in last N minutes of each hour
  (:55/:54/:53/:52-:59). Hour-open :00 still allowed.

Compound eq*0.95/8 · seed 500 · full-universe open24 · displace ON.
User-specified months (not default r12).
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

os.environ.setdefault("BT_INTRA_MAX_MEM", "1500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "16")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
COARSE = os.environ.get("BT_COARSE", "").strip() in {"1", "true", "yes"}

# (year, month, block_last_sec) — 5/6/7/8 min
BLOCK_SECS = (300, 360, 420, 480)
JOBS: list[tuple[int, int, int]] = [
    (2026, 5, s) for s in BLOCK_SECS
] + [
    (2026, 6, s) for s in BLOCK_SECS
]

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_20260506_blocklast_grid" + ("_coarse" if COARSE else "")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_WORKER: dict = {}


def _month_bounds(y: int, m: int) -> tuple[int, int]:
    t0 = datetime(y, m, 1, 0, 0, tzinfo=BJ)
    if m == 12:
        t1 = datetime(y + 1, 1, 1, 0, 0, tzinfo=BJ)
    else:
        t1 = datetime(y, m + 1, 1, 0, 0, tzinfo=BJ)
    return int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)


def _init(span0_ms: int, span1_ms: int) -> None:
    """Load once per worker covering May+Jun span."""
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, span0_ms - bt.DAY_MS, span1_ms)
    stamps_all = ob._all_hour_stamps(maps)
    ib = None
    if not COARSE:
        ib = IntraBarResolver(offline=False, keep_from_ms=span0_ms, http_workers=1)
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps_all"] = stamps_all
    _WORKER["intrabar"] = ib


def _job(spec: tuple[int, int, int]) -> dict:
    y, m, block_last_sec = spec
    maps = _WORKER["maps"]
    stamps_all = _WORKER["stamps_all"]
    ib = _WORKER["intrabar"]
    t_lo, t_hi = _month_bounds(y, m)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]
    if len(stamps) < 24:
        return {
            "ok": False,
            "year": y,
            "month": m,
            "entry_block_last_sec": block_last_sec,
            "error": f"too_few_stamps={len(stamps)}",
        }
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    name = f"{y}{m:02d}_last{block_last_sec // 60}m"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(
        f"[{name}] start hours={len(stamps)} block_last={block_last_sec}s",
        flush=True,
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
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_first_sec=0,
        entry_block_last_sec=int(block_last_sec),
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
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
    )
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass

    mm = block_last_sec // 60
    start_min = 60 - mm
    slim = {
        "ok": True,
        "year": y,
        "month": m,
        "ym": f"{y}-{m:02d}",
        "entry_block_last_sec": int(block_last_sec),
        "block_min": mm,
        "label": f"{y}-{m:02d} :{start_min:02d}-:59 stop ({mm}m)",
        "variant": name,
        "n_hours": len(stamps),
        "range": (
            f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d %H:%M}"
            f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d %H:%M}"
        ),
        "daily_csv": str(daily),
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
    }
    for k in (
        "pnl",
        "equity_end",
        "ret_pct",
        "dd",
        "min_eq",
        "peak",
        "n_enter",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "n_refill_mid",
        "n_poll_fill",
        "win_exit_pct",
        "n_day_melt",
        "n_skip_consec",
        "n_skip_displace",
        "blew",
    ):
        slim[k] = r.get(k)
    print(
        f"[{name}] done ret={slim.get('ret_pct')}% pnl={slim.get('pnl')} "
        f"dd={slim.get('dd')}% enter={slim.get('n_enter')}",
        flush=True,
    )
    return slim


def main() -> int:
    span0, _ = _month_bounds(2026, 5)
    _, span1_cap = _month_bounds(2026, 6)

    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps0)
    del maps0
    gc.collect()
    if not stamps_all:
        print("no stamps", flush=True)
        return 2
    last = stamps_all[-1]
    span1 = min(span1_cap, last + bt.HOUR_MS)

    n_jobs = len(JOBS)
    # 8 combos in parallel; leave CPU headroom (bt-concurrency)
    workers = min(n_jobs, max(1, (os.cpu_count() or 4) - 2), 8)
    if os.environ.get("BT_WORKERS"):
        try:
            workers = max(1, min(n_jobs, int(os.environ["BT_WORKERS"])))
        except ValueError:
            pass
    print(
        f"span={datetime.fromtimestamp(span0/1000,BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp((span1-1)/1000,BJ):%Y-%m-%d} "
        f"eq0={EQ0} coarse={COARSE}",
        flush=True,
    )
    print(
        "rule=entry_block_last (:55/:54/:53/:52-:59); :00 still opens; "
        "compound F_sl10 displace ON",
        flush=True,
    )
    print(f"jobs={n_jobs} workers={workers}", flush=True)

    FLOW.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(span0, span1),
    ) as pool:
        futs = {pool.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            results.append(fut.result())

    key = {
        (r.get("year"), r.get("month"), r.get("entry_block_last_sec")): r
        for r in results
    }
    ordered = [
        key.get(
            (y, m, s),
            {"ok": False, "year": y, "month": m, "entry_block_last_sec": s},
        )
        for y, m, s in JOBS
    ]

    payload = {
        "tag": TAG,
        "question": "May+Jun 2026: block last 5/6/7/8 min of hour (8 combos)",
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "open24 Top250 + F gates",
                "compound eq*0.95/8",
                "displace ON",
                "TP3/SL10 hold18",
                "melt17",
                "consec SL 3→12h flat",
            ],
            "diff_under_test": (
                "entry_block_last_sec in {300,360,420,480} "
                "× months {2026-05,2026-06}"
            ),
            "note": "NOT :00-:10; this is pre-next-hour stop",
        },
        "workers": workers,
        "results": ordered,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# {TAG}",
        f"workers={workers} coarse={COARSE} sizing=COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "rule=stop last N min of hour (:00 still open)",
        "",
        "| ym | stop | ret% | pnl | eq_end | dd% | enter | tp | sl | refill_mid |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in ordered:
        if not r.get("ok", True) and r.get("error"):
            lines.append(
                f"| {r.get('year')}-{int(r.get('month') or 0):02d} | "
                f"last{int(r.get('entry_block_last_sec') or 0)//60}m | "
                f"ERR | | | | | | | |"
            )
            continue
        mm = int(r.get("block_min") or int(r.get("entry_block_last_sec") or 0) // 60)
        start_min = 60 - mm
        lines.append(
            f"| {r.get('ym')} | :{start_min:02d}-:59 ({mm}m) | "
            f"{r.get('ret_pct')} | {r.get('pnl')} | {r.get('equity_end')} | "
            f"{r.get('dd')} | {r.get('n_enter')} | {r.get('n_tp')} | "
            f"{r.get('n_sl')} | {r.get('n_refill_mid')} |"
        )
    lines += ["", f"json={OUT}"]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n" + "\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(
            ("\n" + "\n".join(lines) + "\n").encode("utf-8", errors="replace")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
