#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10: month A/B — :00-:10 停开 vs 不停开 (2-worker parallel).

Set BT_YM=YYYY-MM (default 2026-08). User-specified month (not default r12).
Rule under test: entry_block_first_sec=600 (no new entries in first 10min of hour).
Compound eq*0.95/8 · seed 500 · full-universe open24 · displace ON.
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
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
COARSE = os.environ.get("BT_COARSE", "").strip() in {"1", "true", "yes"}
# BT_YM=YYYY-MM (default 2026-08). Exclusive end = next month 00:00 BJ.
_YM = (os.environ.get("BT_YM") or "2026-08").strip()
_y, _m = [int(x) for x in _YM.split("-", 1)]
T0 = datetime(_y, _m, 1, 0, 0, tzinfo=BJ)
if _m == 12:
    T1_CAP = datetime(_y + 1, 1, 1, 0, 0, tzinfo=BJ)
else:
    T1_CAP = datetime(_y, _m + 1, 1, 0, 0, tzinfo=BJ)
FLOW = ROOT / "runs" / "bt_flows"
_TAG_M = f"{_y}{_m:02d}"
TAG = f"F_sl10_{_TAG_M}_blockfirst10m" + ("_coarse" if COARSE else "")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

VARIANTS = (
    ("no_block", 0),
    ("block_first_10m", 600),
)

_WORKER: dict = {}


def _init(t0_ms: int, last_ms: int) -> None:
    """Load panel once per worker (do not pickle huge maps per job)."""
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [
        t
        for t in ob._all_hour_stamps(maps)
        if t0_ms <= t <= last_ms
    ]
    ib = None
    if not COARSE:
        ib = IntraBarResolver(offline=False, keep_from_ms=t0_ms, http_workers=1)
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["t0"] = t0_ms
    _WORKER["last"] = last_ms


def _job(args: tuple[str, int]) -> dict:
    name, block_first_sec = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    t0_ms = int(_WORKER["t0"])
    last_ms = int(_WORKER["last"])
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    rng = (
        f"{datetime.fromtimestamp(t0_ms / 1000, BJ):%Y-%m-%d %H:%M}"
        f"→{datetime.fromtimestamp(last_ms / 1000, BJ):%Y-%m-%d %H:%M}"
    )
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(
        f"[{name}] start entry_block_first_sec={block_first_sec} hours={len(stamps)}",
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
        k: r.get(k)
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
            "n_skip_day_melt",
            "n_skip_consec",
            "n_skip_displace",
            "blew",
            "range",
        )
    }
    slim["entry_block_first_sec"] = int(block_first_sec)
    slim["variant"] = name
    slim["label"] = (
        f":00-:10停开({block_first_sec // 60}m)"
        if block_first_sec > 0
        else "不停开(全小时可开)"
    )
    slim["sizing"] = f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}"
    slim["range"] = rng
    slim["n_inst"] = len(maps)
    slim["n_hours"] = len(stamps)
    slim["daily_csv"] = str(daily)
    print(
        f"[{name}] done ret={slim.get('ret_pct')}% pnl={slim.get('pnl')} "
        f"dd={slim.get('dd')}% enter={slim.get('n_enter')}",
        flush=True,
    )
    return slim


def main() -> int:
    t_floor = int(T0.timestamp() * 1000)
    t_cap = int(T1_CAP.timestamp() * 1000)
    print("probe stamps (parent, light)…", flush=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps0)
    del maps0
    gc.collect()
    if not stamps_all:
        print("no hour stamps", flush=True)
        return 2
    stamps_aug = [t for t in stamps_all if t_floor <= t < t_cap]
    if len(stamps_aug) < 24:
        print(f"too few Aug stamps: {len(stamps_aug)}", flush=True)
        return 2
    t0 = int(stamps_aug[0])
    last = int(stamps_aug[-1])
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d %H:%M}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d %H:%M}"
    )
    n_jobs = len(VARIANTS)
    workers = min(n_jobs, max(1, (os.cpu_count() or 4) - 2))
    print(
        f"range={rng} hours={len(stamps_aug)} eq0={EQ0} melt={MELT:.0%} "
        f"displace=ON coarse={COARSE}",
        flush=True,
    )
    print(
        "parity: universe=full 1H open24 Top250+gate; compound; "
        "entry_block_first=600s (:00-:10) vs 0",
        flush=True,
    )
    print(f"jobs={n_jobs} workers={workers}", flush=True)

    FLOW.mkdir(parents=True, exist_ok=True)
    by_name: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as pool:
        futs = {pool.submit(_job, v): v[0] for v in VARIANTS}
        for fut in as_completed(futs):
            name = futs[fut]
            by_name[name] = fut.result()

    results = [by_name[n] for n, _ in VARIANTS]
    a, b = results[0], results[1]
    delta = {
        "ret_pct_block_minus_noblock": round(
            float(b.get("ret_pct") or 0) - float(a.get("ret_pct") or 0), 3
        ),
        "pnl_block_minus_noblock": round(
            float(b.get("pnl") or 0) - float(a.get("pnl") or 0), 2
        ),
        "enter_block_minus_noblock": int(b.get("n_enter") or 0)
        - int(a.get("n_enter") or 0),
        "dd_block_minus_noblock": round(
            float(b.get("dd") or 0) - float(a.get("dd") or 0), 2
        ),
    }
    payload = {
        "tag": TAG,
        "question": "block new entries in first 10min of hour (:00-:10) vs full-hour",
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "open24 Top250 + F gates",
                "compound eq*0.95/8",
                "displace ON",
                "TP3/SL10 hold18",
                "melt17 same-day",
                "consec SL 3→12h flat",
            ],
            "approx": [
                "no live ticker provisional freeze (BT 1H only)",
            ],
            "diff_under_test": "entry_block_first_sec=600 (:00-:10 stop) vs 0; hour-open :00 also blocked",
        },
        "range": rng,
        "workers": workers,
        "results": results,
        "delta_block_minus_noblock": delta,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# {TAG}",
        f"range={rng} hours={len(stamps_aug)} coarse={COARSE} workers={workers}",
        f"sizing=COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "rule=:00-:10 no new entries (first 10min of each hour)",
        "",
        "| variant | ret% | pnl | eq_end | dd% | enter | tp | sl | refill_mid |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r['label']} | {r.get('ret_pct')} | {r.get('pnl')} | "
            f"{r.get('equity_end')} | {r.get('dd')} | {r.get('n_enter')} | "
            f"{r.get('n_tp')} | {r.get('n_sl')} | {r.get('n_refill_mid')} |"
        )
    lines += [
        "",
        f"delta(block_first10m - noblock): ret_pct={delta['ret_pct_block_minus_noblock']} "
        f"pnl={delta['pnl_block_minus_noblock']} "
        f"enter={delta['enter_block_minus_noblock']} "
        f"dd={delta['dd_block_minus_noblock']}",
        f"json={OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n" + "\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(("\n" + "\n".join(lines) + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
