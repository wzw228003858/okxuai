#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R5 coarse: push near-survivor r4_sid1_combo (lived to 2026-08-30 @eq~96).

Goal: finish last1y above MIN_EQ=100 under coarse, then precise1m.
"""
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
os.environ.pop("BT_INTRA_CASCADE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_r5_coarse_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# Anchor = r4_sid1_combo ov
_A = {
    "day_flow_mode": "short_if_down",
    "day_flow_btc_thr": 0.01,
    "allow_mid_refill": False,
    "require_top_n_all_abs": True,
    "short_still_worsening": True,
    "tp_pullback_ladder": [0.0, 0.01, 0.015],
    "profit_lock_frac": 0.10,
    "max_slots": 4,
    "daily_loss_frac": 0.10,
    "min_vol": 50e6,
}


def _ov(**kw):
    d = dict(_A)
    d.update(kw)
    return d


VARIANTS: list[tuple[str, dict]] = [
    ("r5_anchor", _ov()),
    ("r5_thr015", _ov(day_flow_btc_thr=0.015)),
    ("r5_thr02", _ov(day_flow_btc_thr=0.02)),
    ("r5_slots3", _ov(max_slots=3)),
    ("r5_slots2", _ov(max_slots=2)),
    ("r5_lever3", _ov(lever=3.0)),
    ("r5_lever2", _ov(lever=2.0)),
    ("r5_slots3_lever3", _ov(max_slots=3, lever=3.0)),
    ("r5_slots2_lever3", _ov(max_slots=2, lever=3.0)),
    ("r5_melt08", _ov(daily_loss_frac=0.08)),
    ("r5_melt06", _ov(daily_loss_frac=0.06)),
    ("r5_v100", _ov(min_vol=100e6)),
    ("r5_abs8", _ov(min_abs_ret=0.08)),
    ("r5_burst2", _ov(tp_burst_cap=2, tp_burst_win_sec=3600, tp_burst_cool_sec=3600)),
    ("r5_plock15", _ov(profit_lock_frac=0.15)),
    ("r5_lossstreak2", _ov(loss_day_streak_cap=2, loss_day_streak_flat=True)),
    ("r5_dsl_cap2", _ov(daily_sl_cap=2)),
    ("r5_hold8", _ov(max_hold_h=8)),
    ("r5_tp2_sl8", _ov(tp=0.02, sl=0.08)),
    ("r5_tp4_sl12", _ov(tp=0.04, sl=0.12)),
    (
        "r5_both_down",
        _ov(day_flow_mode="short_if_both_down", day_flow_btc_thr=0.005),
    ),
    (
        "r5_both_down_1",
        _ov(day_flow_mode="short_if_both_down", day_flow_btc_thr=0.01, max_slots=3, lever=3.0),
    ),
    (
        "r5_survive_pack",
        _ov(
            day_flow_btc_thr=0.015,
            max_slots=3,
            lever=3.0,
            daily_loss_frac=0.08,
            min_vol=50e6,
            tp_burst_cap=2,
            tp_burst_win_sec=3600,
            tp_burst_cool_sec=3600,
            loss_day_streak_cap=2,
            loss_day_streak_flat=True,
            daily_sl_cap=3,
        ),
    ),
    (
        "r5_survive_pack2",
        _ov(
            day_flow_mode="short_if_both_down",
            day_flow_btc_thr=0.01,
            max_slots=2,
            lever=3.0,
            daily_loss_frac=0.08,
            min_vol=100e6,
            require_top_n_all_abs=True,
            short_still_worsening=True,
            tp_burst_cap=2,
            tp_burst_win_sec=1800,
            tp_burst_cool_sec=3600,
            profit_lock_frac=0.12,
            loss_day_streak_cap=2,
            loss_day_streak_flat=True,
        ),
    ),
    (
        "r5_ultra_def",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.02,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "max_slots": 2,
            "lever": 2.0,
            "daily_loss_frac": 0.06,
            "min_vol": 100e6,
            "min_abs_ret": 0.08,
            "tp": 0.03,
            "sl": 0.08,
            "max_hold_h": 8,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 7200,
            "profit_lock_frac": 0.08,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "daily_sl_cap": 2,
            "tp_pullback_ladder": [0.0, 0.015, 0.025],
        },
    ),
]

_only = {x.strip() for x in (os.environ.get("BT_ONLY") or "").split(",") if x.strip()}
if _only:
    VARIANTS = [(a, b) for a, b in VARIANTS if a in _only]

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["deny"] = set(deny_list)


def _run_one(label: str, ov: dict) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    deny = _WORKER["deny"]
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    bt.TOP_N = int(ov.get("top_n", 5))
    ladder = ov.get("tp_pullback_ladder")
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "lever": float(ov.get("lever", bt.LEVER)),
        "max_slots": int(ov.get("max_slots", 8)),
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "tp_burst_cap": int(ov.get("tp_burst_cap", 0) or 0),
        "tp_burst_win_sec": float(ov.get("tp_burst_win_sec", 0) or 0),
        "tp_burst_cool_sec": float(ov.get("tp_burst_cool_sec", 0) or 0),
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": None,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "daily_sl_cap": int(ov.get("daily_sl_cap", 0) or 0),
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "stop_at_max_dd": 0.0,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "day_flow_mode": str(ov.get("day_flow_mode", "off")),
        "day_flow_btc_thr": float(ov.get("day_flow_btc_thr", 0) or 0),
        "allow_mid_refill": bool(ov.get("allow_mid_refill", True)),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "profit_lock_frac": float(ov.get("profit_lock_frac", 0) or 0),
        "loss_day_streak_cap": int(ov.get("loss_day_streak_cap", 0) or 0),
        "loss_day_streak_flat": bool(ov.get("loss_day_streak_flat", False)),
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    gc.collect()
    return {
        "label": label,
        "ov": ov,
        "equity_end": float(r.get("equity_end") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_skip_day_flow": int(r.get("n_skip_day_flow") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True, "stopped_min_eq": True}


def _stop_key(r: dict) -> float:
    stop = str(r.get("stopped_min_eq_day") or "")
    if not stop and not r.get("stopped_min_eq") and float(r.get("equity_end") or 0) >= 100:
        return 9e9  # finished
    if stop and len(stop) >= 10:
        try:
            return int(stop[0:4]) * 400 + int(stop[5:7]) * 32 + int(stop[8:10])
        except Exception:
            return 0.0
    return 0.0


def main() -> int:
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
    cpu = os.cpu_count() or 4
    workers = int(os.environ.get("BT_WORKERS") or min(12, max(1, cpu - 2)))
    workers = min(workers, n)
    print(f"R5 COARSE near-survivor dig | jobs={n} workers={workers} eq0={EQ0}", flush=True)

    rows = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))) as ex:
        futs = {ex.submit(_job, item): item[0] for item in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"stop={row.get('stopped_min_eq_day')} ent={row.get('n_enter')} err={row.get('error')}",
                flush=True,
            )

    # Rank primarily by survival date, then eq, then -dd
    ranked = sorted(
        rows,
        key=lambda r: (
            _stop_key(r),
            float(r.get("equity_end") or 0),
            -float(r.get("dd") or 100),
        ),
        reverse=True,
    )
    survivors = [
        r for r in ranked
        if not r.get("stopped_min_eq") and not r.get("blew") and float(r.get("equity_end") or 0) >= EQ0
    ]
    payload = {
        "tag": TAG,
        "screen_only": True,
        "anchor": "r4_sid1_combo lived to 2026-08-30 @~96",
        "survivors": survivors,
        "best": ranked[0] if ranked else None,
        "rows": rows,
        "ranked_by_survival": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        "COARSE | push sid1_combo near-survivor | ranked by survival",
        "",
        f"{'label':<24} {'eq':>9} {'dd%':>7} {'ent':>5} {'stop':>12}",
        "-" * 64,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<24} "
            f"{float(r.get('equity_end') or 0):9.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter') or 0):5d} "
            f"{str(r.get('stopped_min_eq_day') or ('OK' if not r.get('stopped_min_eq') else '-')):>12}"
        )
    lines.append("")
    lines.append(f"survivors={len(survivors)} {[r.get('label') for r in survivors]}")
    if ranked:
        b = ranked[0]
        lines.append(f"LONGEST/BEST {b.get('label')} eq={b.get('equity_end')} stop={b.get('stopped_min_eq_day')} ov={b.get('ov')}")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)

    cands = survivors[:5] if survivors else ranked[:4]
    (FLOW / f"{TAG}_precise_candidates.json").write_text(
        json.dumps({"candidates": [{"label": r["label"], "ov": r["ov"], "eq": r["equity_end"], "stop": r.get("stopped_min_eq_day")} for r in cands]}, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
