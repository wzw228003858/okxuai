#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 round3: day-flow side + no mid-refill + above200 trend. precise 1m last1y.

Root cause of prior trend_dir long=0: stack+and ≈ all range/bear last1y.
Now: prior BJ-day BTC up → long 涨幅榜 / block short; optional hour-only entries.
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
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_r3_dayflow_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

VARIANTS: list[tuple[str, dict]] = [
    ("r3_base", {}),
    # Day-flow: prior BTC up → long gainers; else short crush
    ("r3_flip_long_up", {"day_flow_mode": "flip_long_up"}),
    ("r3_block_short_up", {"day_flow_mode": "block_short_up"}),
    ("r3_block_both_up", {"day_flow_mode": "block_both_up"}),
    # Hour-open only (no post-TP mid refill)
    ("r3_no_mid", {"allow_mid_refill": False}),
    ("r3_flip_no_mid", {"day_flow_mode": "flip_long_up", "allow_mid_refill": False}),
    (
        "r3_block_both_no_mid",
        {"day_flow_mode": "block_both_up", "allow_mid_refill": False},
    ),
    # above200 trend (more bull days than stack)
    (
        "r3_trend_above200",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_regime_rule": "above200",
            "trend_dual": "off",
        },
    ),
    (
        "r3_trend_above200_no_mid",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_regime_rule": "above200",
            "trend_dual": "off",
            "allow_mid_refill": False,
        },
    ),
    # Combos + light risk
    (
        "r3_flip_no_mid_slots4",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "daily_loss_frac": 0.12,
        },
    ),
    (
        "r3_flip_ladder_no_mid",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
        },
    ),
    (
        "r3_flip_worsen_top5_no_mid",
        {
            "day_flow_mode": "flip_long_up",
            "allow_mid_refill": False,
            "short_still_worsening": True,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "r3_block_both_slots4_melt10",
        {
            "day_flow_mode": "block_both_up",
            "allow_mid_refill": False,
            "max_slots": 4,
            "daily_loss_frac": 0.10,
            "require_top_n_all_abs": True,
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
    from bt_intrabar import IntraBarResolver  # noqa: WPS433

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["deny"] = set(deny_list)


def _run_one(label: str, ov: dict) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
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
        "tp_reentry": str(ov.get("tp_reentry", "immediate")),
        "tp_cool_h": float(ov.get("tp_cool_h", 0.0)),
        "tp_pullback_pct": float(ov.get("tp_pullback_pct", 0.0)),
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "tp_burst_cap": int(ov.get("tp_burst_cap", 0) or 0),
        "tp_burst_win_sec": float(ov.get("tp_burst_win_sec", 0) or 0),
        "tp_burst_cool_sec": float(ov.get("tp_burst_cool_sec", 0) or 0),
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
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
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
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
    workers = int(os.environ.get("BT_WORKERS") or min(8, max(1, cpu - 2)))
    workers = min(workers, n)
    print(
        f"R3 dayflow precise1m last1y | jobs={n} workers={workers} eq0={EQ0} "
        f"min_eq={bt.MIN_EQ} dd_stop={os.environ.get('BT_STOP_MAX_DD', 0)}",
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
                f"dflong={row.get('n_enter_day_flow_long')} mid={row.get('n_refill_mid')} "
                f"err={row.get('error')}",
                flush=True,
            )

    def _score(r: dict) -> float:
        eq = float(r.get("equity_end") or 0)
        dd = float(r.get("dd") or 100)
        pen = 1e6 if r.get("stopped_min_eq") or r.get("blew") or eq < EQ0 else 0
        return eq - 40.0 * dd - pen

    ranked = sorted(rows, key=_score, reverse=True)
    base = next((r for r in rows if r.get("label") == "r3_base"), None)
    best = ranked[0] if ranked else None
    payload = {
        "tag": TAG,
        "parity": {
            "timing": "precise cascade→1m",
            "window": "last1y",
            "sizing": f"compound seed{EQ0:g}",
            "min_eq_stop": bt.MIN_EQ,
            "note": "day_flow uses prior BJ-day BTC/ETH; above200 for MA trend",
        },
        "baseline": base,
        "best": best,
        "rows": rows,
        "ranked_labels": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        "day_flow / no_mid / above200 | precise 1m last1y",
        "",
        f"{'label':<32} {'eq':>9} {'dd%':>7} {'long':>6} {'mid':>6} {'stop':>12}",
        "-" * 80,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<32} "
            f"{float(r.get('equity_end') or 0):9.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter_long') or 0):6d} "
            f"{int(r.get('n_refill_mid') or 0):6d} "
            f"{str(r.get('stopped_min_eq_day') or ('blew' if r.get('blew') else '-')):>12}"
        )
    lines.append("")
    if best:
        lines.append(f"BEST {best.get('label')} eq={best.get('equity_end')} dd={best.get('dd')} ov={best.get('ov')}")
    if base:
        lines.append(f"BASE eq={base.get('equity_end')} dd={base.get('dd')} stop={base.get('stopped_min_eq_day')}")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
