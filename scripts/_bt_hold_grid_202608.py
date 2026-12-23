#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 Aug 2026: max_hold_h sweep (shorter than live 18h) — parallel.

Compound eq*0.95/8 · seed 500 · full-universe open24 · displace ON · last-8m block.
User-specified month (not default r12).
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

YEAR, MONTH = 2026, 8
# live default 18; sweep earlier max-hold + baseline
HOLD_HS: tuple[int, ...] = (6, 8, 10, 12, 14, 16, 18)

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_202608_hold_grid" + ("_coarse" if COARSE else "")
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


def _job(hold_h: int) -> dict:
    maps = _WORKER["maps"]
    stamps_all = _WORKER["stamps_all"]
    ib = _WORKER["intrabar"]
    t_lo, t_hi = _month_bounds(YEAR, MONTH)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]
    if len(stamps) < 24:
        return {
            "ok": False,
            "max_hold_h": hold_h,
            "error": f"too_few_stamps={len(stamps)}",
        }
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    name = f"{YEAR}{MONTH:02d}_hold{hold_h}h"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(f"[{name}] start hours={len(stamps)} max_hold_h={hold_h}", flush=True)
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
        max_hold_h=int(hold_h),
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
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
        "year": YEAR,
        "month": MONTH,
        "ym": f"{YEAR}-{MONTH:02d}",
        "max_hold_h": int(hold_h),
        "variant": name,
        "label": f"{YEAR}-{MONTH:02d} hold≤{hold_h}h",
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
        "n_enter",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "n_refill_mid",
        "win_exit_pct",
        "n_day_melt",
        "n_skip_displace",
        "blew",
    ):
        slim[k] = r.get(k)
    print(
        f"[{name}] done ret={slim.get('ret_pct')}% pnl={slim.get('pnl')} "
        f"dd={slim.get('dd')}% enter={slim.get('n_enter')} maxhold_exits={slim.get('n_maxhold')}",
        flush=True,
    )
    return slim


def main() -> int:
    span0, span1_cap = _month_bounds(YEAR, MONTH)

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

    n_jobs = len(HOLD_HS)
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
        f"rule=max_hold_h in {list(HOLD_HS)}; F_sl10 compound displace ON last8m",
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
        futs = {pool.submit(_job, h): h for h in HOLD_HS}
        for fut in as_completed(futs):
            results.append(fut.result())

    key = {int(r.get("max_hold_h") or -1): r for r in results}
    ordered = [
        key.get(h, {"ok": False, "max_hold_h": h}) for h in HOLD_HS
    ]

    base = key.get(18) or {}
    payload = {
        "tag": TAG,
        "question": f"Aug 2026: max_hold_h sweep {list(HOLD_HS)} (live=18)",
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "open24 Top250 + F gates",
                "compound eq*0.95/8",
                "displace ON",
                "TP3/SL10",
                "melt17",
                "entry_block_last_sec=480",
                "consec SL 3->12h flat",
            ],
            "diff_under_test": f"max_hold_h in {list(HOLD_HS)}",
        },
        "workers": workers,
        "results": ordered,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# {TAG}",
        f"workers={workers} coarse={COARSE} sizing=COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        f"month={YEAR}-{MONTH:02d} max_hold_h={list(HOLD_HS)} (baseline 18)",
        "",
        "| hold_h | ret% | pnl | eq_end | dd% | enter | tp | sl | maxhold_exit | win% | vs18_dPnl |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    base_pnl = float(base.get("pnl") or 0) if base.get("ok") else None
    for r in ordered:
        if not r.get("ok", True) and r.get("error"):
            lines.append(f"| {r.get('max_hold_h')} | ERR | | | | | | | | | |")
            continue
        d = ""
        if base_pnl is not None and r.get("pnl") is not None:
            d = f"{float(r['pnl']) - base_pnl:+.0f}"
        lines.append(
            f"| {r.get('max_hold_h')} | {r.get('ret_pct')} | {r.get('pnl')} | "
            f"{r.get('equity_end')} | {r.get('dd')} | {r.get('n_enter')} | "
            f"{r.get('n_tp')} | {r.get('n_sl')} | {r.get('n_maxhold')} | "
            f"{r.get('win_exit_pct')} | {d} |"
        )

    lines += ["", "## vs hold18", ""]
    if base.get("ok"):
        for h in HOLD_HS:
            if h == 18:
                continue
            r = key.get(h) or {}
            if not r.get("ok"):
                lines.append(f"- hold{h}: missing")
                continue
            d_ret = float(r.get("ret_pct") or 0) - float(base.get("ret_pct") or 0)
            d_pnl = float(r.get("pnl") or 0) - float(base.get("pnl") or 0)
            d_dd = float(r.get("dd") or 0) - float(base.get("dd") or 0)
            lines.append(
                f"- hold{h}h vs 18h: dRet={d_ret:+.2f}pp dPnl={d_pnl:+.0f}U dDd={d_dd:+.2f}pp "
                f"maxhold_exits={r.get('n_maxhold')} (18={base.get('n_maxhold')})"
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
