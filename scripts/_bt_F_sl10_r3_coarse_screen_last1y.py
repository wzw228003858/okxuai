#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast COARSE screen (1H SL-before-TP, no intrabar) for day-flow / structure direction.

NOT live-parity. Use winners only as candidates for precise1m follow-up.

  BT_COARSE=1 (forced)
  BT_WORKERS default min(12, cpu-2)
  BT_EQ0=500  BT_MIN_EQ=100  BT_STOP_MAX_DD=0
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
TAG = f"F_sl10_r3_coarse_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# Direction dig — coarse only. Survivors → precise1m later.
VARIANTS: list[tuple[str, dict]] = [
    ("c_base", {}),
    ("c_flip_long_up", {"day_flow_mode": "flip_long_up"}),
    ("c_block_short_up", {"day_flow_mode": "block_short_up"}),
    ("c_block_both_up", {"day_flow_mode": "block_both_up"}),
    ("c_no_mid", {"allow_mid_refill": False}),
    ("c_flip_no_mid", {"day_flow_mode": "flip_long_up", "allow_mid_refill": False}),
    ("c_block_both_no_mid", {"day_flow_mode": "block_both_up", "allow_mid_refill": False}),
    (
        "c_trend_above200",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_regime_rule": "above200",
            "trend_dual": "off",
        },
    ),
    (
        "c_trend_above200_no_mid",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_regime_rule": "above200",
            "trend_dual": "off",
            "allow_mid_refill": False,
        },
    ),
    (
        "c_trend_bull_block",
        {
            "trend_dir": True,
            "trend_bull_mode": "block",
            "trend_range_mode": "short",
            "trend_regime_rule": "above200",
            "trend_dual": "off",
            "allow_mid_refill": False,
        },
    ),
    (
        "c_block_both_slots4",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "daily_loss_frac": 0.12,
        },
    ),
    (
        "c_block_both_top5_slots4",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "require_top_n_all_abs": True,
            "daily_loss_frac": 0.10,
        },
    ),
    (
        "c_flip_slots4_melt12",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "daily_loss_frac": 0.12,
        },
    ),
    (
        "c_skip_maj02_no_mid",
        {"skip_major_up": 0.02, "skip_major_mode": "both", "allow_mid_refill": False},
    ),
    (
        "c_block_both_worsen",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "short_still_worsening": True,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "c_flip_ladder",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
        },
    ),
    # More aggressive direction probes
    (
        "c_flip_tp2_sl8",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "tp": 0.02,
            "sl": 0.08,
            "max_slots": 4,
        },
    ),
    (
        "c_block_both_tp4_sl8",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "tp": 0.04,
            "sl": 0.08,
            "max_slots": 4,
        },
    ),
    (
        "c_block_both_hold8",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_hold_h": 8,
            "max_slots": 4,
        },
    ),
    (
        "c_btc_up_block_only",
        {
            "day_flow_mode": "block_short_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "require_top_n_all_abs": True,
            "short_still_worsening": True,
            "daily_loss_frac": 0.10,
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
    _WORKER["intrabar"] = None  # coarse: 1H SL-before-TP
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
        "max_slots": max_slots,
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": float(ov.get("sl_cool_h", 1.0)),
        "tp_reentry": "immediate",
        "tp_cool_h": 0.0,
        "tp_pullback_pct": 0.0,
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": None,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": int(ov.get("consec_sl_cap", 3)),
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "stop_at_min_eq": True,
        "stop_at_max_dd": float(os.environ.get("BT_STOP_MAX_DD") or 0.0),
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "trend_dir": bool(ov.get("trend_dir", False)),
        "trend_bull_mode": str(ov.get("trend_bull_mode", "long")),
        "trend_range_mode": str(ov.get("trend_range_mode", "mix")),
        "trend_regime_rule": str(ov.get("trend_regime_rule", "stack")),
        "trend_dual": str(ov.get("trend_dual", "off")),
        "day_flow_mode": str(ov.get("day_flow_mode", "off")),
        "allow_mid_refill": bool(ov.get("allow_mid_refill", True)),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "skip_major_up": float(ov.get("skip_major_up", 0) or 0),
        "skip_major_mode": str(ov.get("skip_major_mode", "both")),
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
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_enter_day_flow_long": int(r.get("n_enter_day_flow_long") or 0),
        "n_skip_day_flow": int(r.get("n_skip_day_flow") or 0),
        "n_refill_mid": int(r.get("n_refill_mid") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "blew": bool(r.get("blew")),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "n_enter_by_regime": r.get("n_enter_by_regime"),
    }


def _job(item: tuple[str, dict]) -> dict:
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True}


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
        f"R3 COARSE screen last1y | jobs={n} workers={workers} eq0={EQ0} "
        f"min_eq={bt.MIN_EQ} | 1H SL-before-TP (NOT precise)",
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
                f"stop={row.get('stopped_min_eq_day')} long={row.get('n_enter_long')} "
                f"err={row.get('error')}",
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
                surv = float(stop[5:7]) * 30 + float(stop[8:10])
            except Exception:
                surv = 0.0
        return eq - 35.0 * dd + surv - pen

    ranked = sorted(rows, key=_score, reverse=True)
    base = next((r for r in rows if r.get("label") == "c_base"), None)
    best = ranked[0] if ranked else None
    survivors = [r for r in ranked if not r.get("stopped_min_eq") and float(r.get("equity_end") or 0) >= EQ0]
    payload = {
        "tag": TAG,
        "screen_only": True,
        "parity": {
            "timing": "COARSE 1H SL-before-TP — NOT live / NOT precise1m",
            "window": "last1y",
            "sizing": f"compound seed{EQ0:g}",
        },
        "baseline": base,
        "best": best,
        "survivors": survivors,
        "rows": rows,
        "ranked_labels": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        "COARSE 1H SL-before-TP | last1y | SCREEN ONLY (not precise)",
        "",
        f"{'label':<32} {'eq':>9} {'ret%':>8} {'dd%':>7} {'long':>5} {'stop':>12}",
        "-" * 82,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<32} "
            f"{float(r.get('equity_end') or 0):9.1f} "
            f"{float(r.get('ret_pct') or 0):8.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter_long') or 0):5d} "
            f"{str(r.get('stopped_min_eq_day') or ('blew' if r.get('blew') else '-')):>12}"
        )
    lines.append("")
    lines.append(f"survivors(eq>=seed, no min_eq stop)={len(survivors)} {[r.get('label') for r in survivors]}")
    if best:
        lines.append(f"BEST {best.get('label')} eq={best.get('equity_end')} dd={best.get('dd')} ov={best.get('ov')}")
    if base:
        lines.append(f"BASE eq={base.get('equity_end')} dd={base.get('dd')} stop={base.get('stopped_min_eq_day')}")
    lines.append("Next: precise1m only on survivors / top direction — not this table as live.")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
