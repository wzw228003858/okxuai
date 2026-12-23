#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse R4 autonomous dig — build on block-up direction + user methods.

Screen only: 1H SL-before-TP. Survivors → precise1m.

Axes (user methods + coarse lesson):
  - day_flow: block_both / short_if_down (+ thr)
  - no mid refill
  - require_top_n_all_abs (冻榜凑不齐不开)
  - tp_burst / tp_ladder
  - profit_lock
  - slots / melt / min_vol / worsen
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
TAG = f"F_sl10_r4_coarse_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

VARIANTS: list[tuple[str, dict]] = [
    ("r4_base", {}),
    # --- short only after down day ---
    ("r4_sid0", {"day_flow_mode": "short_if_down", "day_flow_btc_thr": 0.0, "allow_mid_refill": False}),
    ("r4_sid05", {"day_flow_mode": "short_if_down", "day_flow_btc_thr": 0.005, "allow_mid_refill": False}),
    ("r4_sid1", {"day_flow_mode": "short_if_down", "day_flow_btc_thr": 0.01, "allow_mid_refill": False}),
    ("r4_sid2", {"day_flow_mode": "short_if_down", "day_flow_btc_thr": 0.02, "allow_mid_refill": False}),
    # --- block both up (best prior direction) + user knobs ---
    (
        "r4_bb_nomid",
        {"day_flow_mode": "block_both_up", "allow_mid_refill": False},
    ),
    (
        "r4_bb_thr05_nomid",
        {
            "day_flow_mode": "block_both_up",
            "day_flow_btc_thr": 0.005,
            "allow_mid_refill": False,
        },
    ),
    (
        "r4_bb_top5_nomid",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r4_bb_worsen_top5",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
        },
    ),
    (
        "r4_bb_burst2",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 1800,
        },
    ),
    (
        "r4_bb_burst3_1h",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "tp_burst_cap": 3,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
        },
    ),
    (
        "r4_bb_ladder",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
        },
    ),
    (
        "r4_bb_plock08",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "profit_lock_frac": 0.08,
        },
    ),
    (
        "r4_bb_plock15",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "profit_lock_frac": 0.15,
        },
    ),
    (
        "r4_bb_slots3_melt10",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_slots": 3,
            "daily_loss_frac": 0.10,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r4_bb_slots4_v50",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "min_vol": 50e6,
            "daily_loss_frac": 0.12,
        },
    ),
    (
        "r4_bb_combo",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 1800,
            "tp_burst_cool_sec": 3600,
            "profit_lock_frac": 0.10,
            "max_slots": 4,
            "daily_loss_frac": 0.10,
        },
    ),
    # --- short_if_down packs ---
    (
        "r4_sid1_top5_burst",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "require_top_n_all_abs": True,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 1800,
            "max_slots": 4,
        },
    ),
    (
        "r4_sid1_combo",
        {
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
        },
    ),
    (
        "r4_sid2_slots3",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.02,
            "allow_mid_refill": False,
            "max_slots": 3,
            "require_top_n_all_abs": True,
            "daily_loss_frac": 0.08,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 3600,
            "tp_burst_cool_sec": 3600,
        },
    ),
    # --- lever cut / hold / abs ---
    (
        "r4_bb_lever3",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "lever": 3.0,
            "max_slots": 4,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r4_sid1_lever3",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.01,
            "allow_mid_refill": False,
            "lever": 3.0,
            "max_slots": 4,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r4_bb_abs8",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "min_abs_ret": 0.08,
            "require_top_n_all_abs": True,
            "max_slots": 4,
        },
    ),
    (
        "r4_bb_hold8_slots3",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_hold_h": 8,
            "max_slots": 3,
            "daily_loss_frac": 0.10,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r4_loss_streak2",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "loss_day_streak_cap": 2,
            "loss_day_streak_flat": True,
            "require_top_n_all_abs": True,
            "max_slots": 4,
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
    max_slots = int(ov.get("max_slots", 8))
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "lever": float(ov.get("lever", bt.LEVER)),
        "max_slots": max_slots,
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_cool_h": 0.0,
        "tp_pullback_pct": 0.0,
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
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "stop_at_max_dd": float(os.environ.get("BT_STOP_MAX_DD") or 0.0),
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
        "n_profit_lock": int(r.get("n_profit_lock") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
        "error": None,
    }


def _job(item: tuple[str, dict]) -> dict:
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True, "stopped_min_eq": True}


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
    print(
        f"R4 COARSE dig | jobs={n} workers={workers} eq0={EQ0} min_eq={bt.MIN_EQ} | 1H SL-before-TP",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))
    ) as ex:
        futs = {ex.submit(_job, item): item[0] for item in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"stop={row.get('stopped_min_eq_day')} ent={row.get('n_enter')} "
                f"skipdf={row.get('n_skip_day_flow')} err={row.get('error')}",
                flush=True,
            )

    def _score(r: dict) -> float:
        eq = float(r.get("equity_end") or 0)
        dd = float(r.get("dd") or 100)
        pen = 1e6 if r.get("stopped_min_eq") or r.get("blew") or eq < EQ0 else 0
        stop = str(r.get("stopped_min_eq_day") or "")
        surv = 0.0
        if stop and len(stop) >= 10:
            try:
                y, m, d = int(stop[0:4]), int(stop[5:7]), int(stop[8:10])
                surv = y * 400 + m * 32 + d
            except Exception:
                surv = 0.0
        elif not stop and eq >= EQ0:
            surv = 9e8
        return eq - 30.0 * dd + surv * 0.01 - pen

    ranked = sorted(rows, key=_score, reverse=True)
    survivors = [
        r
        for r in ranked
        if (not r.get("stopped_min_eq"))
        and (not r.get("blew"))
        and float(r.get("equity_end") or 0) >= EQ0
    ]
    base = next((r for r in rows if r.get("label") == "r4_base"), None)
    best = ranked[0] if ranked else None
    payload = {
        "tag": TAG,
        "screen_only": True,
        "survivors": survivors,
        "best": best,
        "baseline": base,
        "rows": rows,
        "ranked_labels": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        "COARSE dig | user methods + short_if_down | NOT precise",
        "",
        f"{'label':<28} {'eq':>9} {'dd%':>7} {'ent':>6} {'stop':>12}",
        "-" * 70,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<28} "
            f"{float(r.get('equity_end') or 0):9.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{str(r.get('stopped_min_eq_day') or ('blew' if r.get('blew') else '-')):>12}"
        )
    lines.append("")
    lines.append(f"survivors={len(survivors)} {[r.get('label') for r in survivors]}")
    if best:
        lines.append(f"BEST {best.get('label')} eq={best.get('equity_end')} dd={best.get('dd')} ov={best.get('ov')}")
    if base:
        lines.append(f"BASE eq={base.get('equity_end')} stop={base.get('stopped_min_eq_day')}")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)

    # Auto-queue precise follow-up list
    follow = survivors[:5] if survivors else ranked[:3]
    follow_path = FLOW / f"{TAG}_precise_candidates.json"
    follow_path.write_text(
        json.dumps(
            {
                "from": TAG,
                "note": "survivors preferred; else top-3 by score for precise1m check",
                "candidates": [{"label": r.get("label"), "ov": r.get("ov"), "eq": r.get("equity_end"), "dd": r.get("dd"), "stop": r.get("stopped_min_eq_day")} for r in follow],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"precise candidates → {follow_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
