#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 Aug 2026: post-TP/SL poll wait sweep (10/20/30/60s).

Compound eq*0.95/8 · seed 500 · full-universe open24 · displace ON · last-8m.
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
# 30s = live baseline; user asked 10/20/60
POLL_SECS: tuple[int, ...] = (10, 20, 30, 60)

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_202608_poll_grid" + ("_coarse" if COARSE else "")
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


def _job(poll_sec: int) -> dict:
    maps = _WORKER["maps"]
    stamps_all = _WORKER["stamps_all"]
    ib = _WORKER["intrabar"]
    t_lo, t_hi = _month_bounds(YEAR, MONTH)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]
    if len(stamps) < 24:
        return {
            "ok": False,
            "poll_sec": poll_sec,
            "error": f"too_few_stamps={len(stamps)}",
        }
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    name = f"{YEAR}{MONTH:02d}_poll{poll_sec}s"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(f"[{name}] start hours={len(stamps)} poll_sec={poll_sec}", flush=True)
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
        poll_sec=float(poll_sec),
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
        "poll_sec": int(poll_sec),
        "variant": name,
        "label": f"{YEAR}-{MONTH:02d} poll={poll_sec}s",
        "baseline_30s": int(poll_sec) == 30,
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
        "n_poll_fill",
        "win_exit_pct",
        "n_day_melt",
        "n_skip_displace",
        "blew",
    ):
        slim[k] = r.get(k)
    print(
        f"[{name}] done ret={slim.get('ret_pct')}% pnl={slim.get('pnl')} "
        f"dd={slim.get('dd')}% enter={slim.get('n_enter')} "
        f"refill_mid={slim.get('n_refill_mid')}",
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

    n_jobs = len(POLL_SECS)
    workers = min(n_jobs, max(1, (os.cpu_count() or 4) - 2), 4)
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
        f"parity=F_sl10 compound displace ON last8m hold18; "
        f"vary poll_sec in {list(POLL_SECS)} (post-TP wait + mid-hour poll grid)",
        flush=True,
    )
    print(f"jobs={n_jobs} workers={workers}", flush=True)

    FLOW.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(span0, span1),
    ) as ex:
        futs = {ex.submit(_job, p): p for p in POLL_SECS}
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                p = futs[fut]
                results.append({"ok": False, "poll_sec": p, "error": repr(e)})

    results.sort(key=lambda x: int(x.get("poll_sec") or 0))
    base = next((r for r in results if r.get("baseline_30s") and r.get("ok")), None)
    for r in results:
        if not r.get("ok") or base is None or r.get("baseline_30s"):
            continue
        try:
            r["vs_30s"] = {
                "dPnl": round(float(r["pnl"]) - float(base["pnl"]), 2),
                "dRet_pp": round(float(r["ret_pct"]) - float(base["ret_pct"]), 2),
                "dEnter": int(r["n_enter"] or 0) - int(base["n_enter"] or 0),
                "dRefillMid": int(r.get("n_refill_mid") or 0)
                - int(base.get("n_refill_mid") or 0),
            }
        except Exception:
            pass

    payload = {
        "tag": TAG,
        "parity": (
            "F_sl10 Aug2026; compound eq*0.95/8; full univ open24; displace; "
            "last8m; hold18; poll_sec sweep (refill wait + mid-hour entry grid)"
        ),
        "ym": f"{YEAR}-{MONTH:02d}",
        "eq0": EQ0,
        "poll_secs": list(POLL_SECS),
        "results": results,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"eq0={EQ0} polls={list(POLL_SECS)}",
        f"{'poll':>6} {'pnl':>10} {'ret%':>8} {'dd%':>7} {'enter':>6} "
        f"{'refill':>7} {'vs30 pnl':>10}",
    ]
    for r in results:
        if not r.get("ok"):
            lines.append(f"{r.get('poll_sec'):>6} FAIL {r.get('error')}")
            continue
        vs = r.get("vs_30s") or {}
        d = vs.get("dPnl")
        d_s = f"{d:+.1f}" if d is not None else ("0.0" if r.get("baseline_30s") else "-")
        lines.append(
            f"{r['poll_sec']:>6} {float(r['pnl']):>10.1f} {float(r['ret_pct']):>8.2f} "
            f"{float(r['dd']):>7.2f} {int(r['n_enter']):>6} "
            f"{int(r.get('n_refill_mid') or 0):>7} {d_s:>10}"
        )
    lines.append(f"json={OUT}")
    text = "\n".join(lines)
    TXT.write_text(text + "\n", encoding="utf-8")
    print(text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
