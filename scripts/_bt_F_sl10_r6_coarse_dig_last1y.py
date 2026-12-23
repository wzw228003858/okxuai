#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R6 coarse: even more defensive / selective than R5 if R5 has 0 survivors."""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ["BT_COARSE"] = "1"

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_r6_coarse_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

VARIANTS = [
    (
        "r6_sid015_s2_l2",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.015,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 2,
            "lever": 2.0,
            "daily_loss_frac": 0.06,
            "min_vol": 100e6,
            "min_abs_ret": 0.08,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 7200,
            "profit_lock_frac": 0.08,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 2,
            "tp_pullback_ladder": [0.0, 0.015, 0.025],
            "max_hold_h": 8,
            "sl": 0.08,
        },
    ),
    (
        "r6_both_s2_l2",
        {
            "day_flow_mode": "short_if_both_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 2,
            "lever": 2.0,
            "daily_loss_frac": 0.08,
            "min_vol": 100e6,
            "profit_lock_frac": 0.10,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 2,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
        },
    ),
    (
        "r6_sid02_s3_l3_plock",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.02,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 3,
            "lever": 3.0,
            "daily_loss_frac": 0.08,
            "min_vol": 50e6,
            "profit_lock_frac": 0.12,
            "tp_pullback_ladder": [0.0, 0.01, 0.02],
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 1800,
            "tp_burst_cool_sec": 3600,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
        },
    ),
    (
        "r6_sid01_s2_l3_v50",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 2,
            "lever": 3.0,
            "min_vol": 50e6,
            "daily_loss_frac": 0.08,
            "daily_sl_cap": 2,
            "tp_burst_cap": 3,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
            "profit_lock_frac": 0.10,
        },
    ),
    (
        "r6_bb_s2_l2_top5",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 2,
            "lever": 2.0,
            "daily_loss_frac": 0.08,
            "min_vol": 100e6,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 2,
            "profit_lock_frac": 0.10,
        },
    ),
    (
        "r6_sid015_s3_l2_hold8",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.015,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "max_slots": 3,
            "lever": 2.0,
            "max_hold_h": 8,
            "daily_loss_frac": 0.08,
            "min_vol": 50e6,
            "tp": 0.025,
            "sl": 0.08,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
            "profit_lock_frac": 0.08,
        },
    ),
    (
        "r6_almost_year",
        {
            # closest to r4_sid1_combo but lever3 slots3 melt08
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
            "profit_lock_frac": 0.10,
            "max_slots": 3,
            "lever": 3.0,
            "daily_loss_frac": 0.08,
            "min_vol": 50e6,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 3,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
        },
    ),
    (
        "r6_almost_year_l2",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
            "profit_lock_frac": 0.12,
            "max_slots": 3,
            "lever": 2.0,
            "daily_loss_frac": 0.08,
            "min_vol": 50e6,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 2,
        },
    ),
]

_WORKER: dict = {}


def _load_deny():
    out = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        if str(x).strip():
            out.add(str(x).strip())
    return out


def _init(keep_ms, last_ms, deny_list):
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER.update(maps=maps, stamps=stamps, deny=set(deny_list))


def _run_one(label, ov):
    maps, stamps, deny = _WORKER["maps"], _WORKER["stamps"], _WORKER["deny"]
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    ladder = ov.get("tp_pullback_ladder")
    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=float(ov.get("tp", 0.03)),
        sl=float(ov.get("sl", 0.10)),
        lever=float(ov.get("lever", bt.LEVER)),
        max_slots=int(ov.get("max_slots", 8)),
        max_hold_h=int(ov.get("max_hold_h", 18)),
        sl_cool_h=1.0,
        tp_reentry="immediate",
        tp_pullback_ladder=list(ladder) if ladder else None,
        tp_burst_cap=int(ov.get("tp_burst_cap", 0) or 0),
        tp_burst_win_sec=float(ov.get("tp_burst_win_sec", 0) or 0),
        tp_burst_cool_sec=float(ov.get("tp_burst_cool_sec", 0) or 0),
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=None,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=float(ov.get("daily_loss_frac", 0.17)),
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_cap=int(ov.get("daily_sl_cap", 0) or 0),
        board_displace_filter=True,
        require_top_n_all_abs=bool(ov.get("require_top_n_all_abs", False)),
        min_list_age_days=30.0,
        stop_at_min_eq=True,
        stop_at_max_dd=0.0,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(a6.SL_BOOK_MARGIN),
        day_flow_mode=str(ov.get("day_flow_mode", "off")),
        day_flow_btc_thr=float(ov.get("day_flow_btc_thr", 0) or 0),
        allow_mid_refill=bool(ov.get("allow_mid_refill", True)),
        short_still_worsening=bool(ov.get("short_still_worsening", False)),
        profit_lock_frac=float(ov.get("profit_lock_frac", 0) or 0),
        loss_day_streak_cap=int(ov.get("loss_day_streak_cap", 0) or 0),
        loss_day_streak_flat=bool(ov.get("loss_day_streak_flat", False)),
        daily_path=FLOW / f"{TAG}_{label}_daily.csv",
    )
    gc.collect()
    return {
        "label": label,
        "ov": ov,
        "equity_end": float(r.get("equity_end") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
    }


def _job(item):
    try:
        return _run_one(*item)
    except Exception as e:
        return {"label": item[0], "ov": item[1], "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True, "stopped_min_eq": True}


def _sk(r):
    s = str(r.get("stopped_min_eq_day") or "")
    if not r.get("stopped_min_eq") and float(r.get("equity_end") or 0) >= EQ0:
        return 9e9
    if len(s) >= 10:
        try:
            return int(s[0:4]) * 400 + int(s[5:7]) * 32 + int(s[8:10])
        except Exception:
            return 0
    return 0


def main():
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()
    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 10), n)
    print(f"R6 COARSE | jobs={n} workers={workers}", flush=True)
    rows = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))) as ex:
        futs = {ex.submit(_job, it): it[0] for it in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            row = fut.result()
            rows.append(row)
            print(f"[{done}/{n}] {row.get('label')}: eq={row.get('equity_end')} stop={row.get('stopped_min_eq_day')} err={row.get('error')}", flush=True)
    ranked = sorted(rows, key=lambda r: (_sk(r), float(r.get("equity_end") or 0)), reverse=True)
    surv = [r for r in ranked if not r.get("stopped_min_eq") and float(r.get("equity_end") or 0) >= EQ0]
    payload = {"tag": TAG, "survivors": surv, "best": ranked[0] if ranked else None, "rows": rows}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"=== {TAG} ===", f"survivors={len(surv)}"]
    for r in ranked:
        lines.append(f"{r.get('label')}: eq={r.get('equity_end')} dd={r.get('dd')} stop={r.get('stopped_min_eq_day')}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    cands = surv[:5] if surv else ranked[:4]
    (FLOW / f"{TAG}_precise_candidates.json").write_text(
        json.dumps({"candidates": [{"label": r["label"], "ov": r["ov"], "eq": r.get("equity_end"), "stop": r.get("stopped_min_eq_day")} for r in cands]}, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
