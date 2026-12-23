#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 grid: Jan–May 2026 × :00-:03 stop vs no_block (10 jobs).

Rule: entry_block_first_sec=180 — no new entries in first 3 minutes of each hour
  (including hour-open :00). Contrast: entry_block_first_sec=0.

entry_block_last_sec=0 (isolate first-3m only).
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

# (year, month, entry_block_first_sec)
BLOCK_FIRST = (0, 180)  # no_block / :00-:03 stop
MONTHS = ((2026, 1), (2026, 2), (2026, 3), (2026, 4), (2026, 5))
JOBS: list[tuple[int, int, int]] = [
    (y, m, bf) for y, m in MONTHS for bf in BLOCK_FIRST
]

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_20260105_blockfirst3m_grid" + ("_coarse" if COARSE else "")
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
    y, m, block_first_sec = spec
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
            "entry_block_first_sec": block_first_sec,
            "error": f"too_few_stamps={len(stamps)}",
        }
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    mm = int(block_first_sec) // 60
    tag = "noblock" if block_first_sec <= 0 else f"first{mm}m"
    name = f"{y}{m:02d}_{tag}"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(
        f"[{name}] start hours={len(stamps)} block_first={block_first_sec}s",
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
        entry_block_first_sec=int(block_first_sec),
        entry_block_last_sec=0,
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

    slim = {
        "ok": True,
        "year": y,
        "month": m,
        "ym": f"{y}-{m:02d}",
        "entry_block_first_sec": int(block_first_sec),
        "block_min": mm,
        "label": (
            f"{y}-{m:02d} no_block"
            if block_first_sec <= 0
            else f"{y}-{m:02d} :00-:{mm:02d} stop ({mm}m)"
        ),
        "variant": name,
        "n_hours": len(stamps),
        "range": (
            f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d %H:%M}"
            f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d %H:%M}"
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
    span0, _ = _month_bounds(2026, 1)
    _, span1_cap = _month_bounds(2026, 5)

    print("probe stamps...", flush=True)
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
    # leave CPU headroom (bt-concurrency)
    workers = min(n_jobs, max(1, (os.cpu_count() or 4) - 2), 8)
    if os.environ.get("BT_WORKERS"):
        try:
            workers = max(1, min(n_jobs, int(os.environ["BT_WORKERS"])))
        except ValueError:
            pass
    print(
        f"span={datetime.fromtimestamp(span0/1000,BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp((span1-1)/1000,BJ):%Y-%m-%d} "
        f"eq0={EQ0} coarse={COARSE}",
        flush=True,
    )
    print(
        "rule=entry_block_first 0 vs 180s (:00-:03); last=0; "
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
        (r.get("year"), r.get("month"), r.get("entry_block_first_sec")): r
        for r in results
    }
    ordered = [
        key.get(
            (y, m, s),
            {"ok": False, "year": y, "month": m, "entry_block_first_sec": s},
        )
        for y, m, s in JOBS
    ]

    payload = {
        "tag": TAG,
        "question": "Jan-May 2026: :00-:03 stop vs no_block (10 combos)",
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "open24 Top250 + F gates",
                "compound eq*0.95/8",
                "displace ON",
                "TP3/SL10 hold18",
                "melt17",
                "consec SL 3->12h flat",
            ],
            "diff_under_test": (
                "entry_block_first_sec in {0,180} x months {2026-01..05}; "
                "entry_block_last_sec=0"
            ),
            "note": ":00-:03 stop also blocks hour-open :00; first open ~:03+",
        },
        "workers": workers,
        "results": ordered,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# {TAG}",
        f"workers={workers} coarse={COARSE} sizing=COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "rule=:00-:03 stop (first=180) vs no_block (first=0); last=0",
        "",
        "| ym | rule | ret% | pnl | eq_end | dd% | enter | tp | sl | refill_mid |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in ordered:
        if not r.get("ok", True) and r.get("error"):
            lines.append(
                f"| {r.get('year')}-{int(r.get('month') or 0):02d} | "
                f"first{int(r.get('entry_block_first_sec') or 0)//60}m | "
                f"ERR | | | | | | | |"
            )
            continue
        bf = int(r.get("entry_block_first_sec") or 0)
        rule = "no_block" if bf <= 0 else f":00-:{bf // 60:02d} stop"
        lines.append(
            f"| {r.get('ym')} | {rule} | "
            f"{r.get('ret_pct')} | {r.get('pnl')} | {r.get('equity_end')} | "
            f"{r.get('dd')} | {r.get('n_enter')} | {r.get('n_tp')} | "
            f"{r.get('n_sl')} | {r.get('n_refill_mid')} |"
        )

    lines += ["", "## delta (first3m - noblock)", ""]
    for y, m in MONTHS:
        a = key.get((y, m, 0)) or {}
        b = key.get((y, m, 180)) or {}
        if not a.get("ok") or not b.get("ok"):
            lines.append(f"- {y}-{m:02d}: missing")
            continue
        try:
            d_ret = float(b.get("ret_pct") or 0) - float(a.get("ret_pct") or 0)
            d_dd = float(b.get("dd") or 0) - float(a.get("dd") or 0)
            d_en = int(b.get("n_enter") or 0) - int(a.get("n_enter") or 0)
        except Exception:
            lines.append(f"- {y}-{m:02d}: parse_err")
            continue
        lines.append(
            f"- {y}-{m:02d}: dRet={d_ret:+.2f}pp dDd={d_dd:+.2f}pp dEnter={d_en:+d}"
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
