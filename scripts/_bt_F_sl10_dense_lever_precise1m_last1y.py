#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Precise1m dense: density-preserving lever ablation (anti-overfit).

Only ONE new idea per variant on live-like 8slot mid dense base.
No calendar thr grids. Select by last1y finish (eq>=200) + SL% + n_enter.

Known: hard overnight/major/sl-flat stacks all died.
Only precise finish eq>=200 so far: r5_abs8 (starve: abs8, no mid, 4slot) eq~347 ent~281.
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
os.environ.setdefault("BT_MIN_EQ", "200")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
OLD_TARGET = 1_116_458.0
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_dense_lever_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_BASE = {
    "max_slots": 8,
    "allow_mid_refill": True,
    "daily_loss_frac": 0.17,
    "min_vol": 20e6,
    "min_abs_ret": 0.05,
    "cool": False,
    "tp_reentry": "immediate",
    "tp_cool_h": 0.0,
    "poll_sec": 30.0,
    "daily_sl_soft_cap": 0,
    "daily_sl_soft_mult": 0.5,
    "burst_sl_cap": 0,
    "burst_sl_cool_h": 0.0,
    "max_bounce_from_low24": 0.0,
    "short_still_worsening": False,
    "day_flow_mode": "off",
    "day_flow_btc_thr": 0.0,
    "entry_block_first_sec": 0,
}


def _d(**kw):
    x = dict(_BASE)
    x.update(kw)
    return x


# One idea each — density-friendly, general failure modes
VARIANTS: list[tuple[str, dict]] = [
    ("h0_base", _d()),
    # direction: only short when both majors prior-day down (keeps book on dump days)
    ("h1_both_down", _d(day_flow_mode="short_if_both_down", day_flow_btc_thr=0.0)),
    # soft size after day SL (no hard flat / stop — preserve entry count)
    ("h2_sl_soft2", _d(daily_sl_soft_cap=2, daily_sl_soft_mult=0.5)),
    # same-inst post-TP cool (anti-whipsaw reopen; other names still fill)
    ("h3_tp_cool05", _d(tp_reentry="cool", tp_cool_h=0.5)),
    # burst SL cool (squeeze cascade)
    ("h4_burst4_12h", _d(burst_sl_cap=4, burst_sl_cool_h=12.0)),
    # bounce skip alone
    ("h5_bounce15", _d(max_bounce_from_low24=0.15)),
    # past5 coolskip (live usually off)
    ("h6_past5_cool", _d(cool=True)),
    # slower mid refill
    ("h7_poll60", _d(poll_sec=60.0)),
    # skip first 10m of hour (besides last 8m block)
    ("h8_block_first10m", _d(entry_block_first_sec=600)),
    # minimal soft stack (still density-first, no hard flat)
    (
        "h9_soft_stack",
        _d(
            day_flow_mode="short_if_both_down",
            day_flow_btc_thr=0.0,
            daily_sl_soft_cap=2,
            daily_sl_soft_mult=0.5,
            tp_reentry="cool",
            tp_cool_h=0.5,
        ),
    ),
    # bridge toward survivor density: abs6 mid keep 8slot (milder than abs8)
    ("h10_abs06_mid", _d(min_abs_ret=0.06)),
    ("h11_abs06_worsen", _d(min_abs_ret=0.06, short_still_worsening=True)),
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
        if str(x).strip():
            out.add(str(x).strip())
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps=stamps, intrabar=ib, deny=set(deny_list))


def _run_one(label: str, ov: dict) -> dict:
    maps, stamps, ib, deny = _WORKER["maps"], _WORKER["stamps"], _WORKER["intrabar"], _WORKER["deny"]
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    bt.TOP_N = 5
    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        cool=bool(ov.get("cool", False)),
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        lever=float(bt.LEVER),
        max_slots=int(ov.get("max_slots", 8)),
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry=str(ov.get("tp_reentry", "immediate")),
        tp_cool_h=float(ov.get("tp_cool_h", 0) or 0),
        entry_window_sec=0,
        entry_block_last_sec=480,
        entry_block_first_sec=int(ov.get("entry_block_first_sec", 0) or 0),
        poll_sec=float(ov.get("poll_sec", 30) or 30),
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=float(ov.get("daily_loss_frac", 0.17)),
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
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
        max_bounce_from_low24=float(ov.get("max_bounce_from_low24", 0) or 0),
        daily_sl_soft_cap=int(ov.get("daily_sl_soft_cap", 0) or 0),
        daily_sl_soft_mult=float(ov.get("daily_sl_soft_mult", 0.5) or 0.5),
        burst_sl_cap=int(ov.get("burst_sl_cap", 0) or 0),
        burst_sl_cool_h=float(ov.get("burst_sl_cool_h", 0) or 0),
        daily_path=FLOW / f"{TAG}_{label}_daily.csv",
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    eq = float(r.get("equity_end") or 0)
    n_tp = int(r.get("n_tp") or 0)
    n_sl = int(r.get("n_sl") or 0)
    n_ex = max(1, n_tp + n_sl + int(r.get("n_maxhold") or 0))
    return {
        "label": label,
        "ov": ov,
        "equity_end": eq,
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_maxhold": int(r.get("n_maxhold") or 0),
        "sl_rate_pct": round(100.0 * n_sl / n_ex, 2),
        "n_skip_day_flow": int(r.get("n_skip_day_flow") or 0),
        "n_skip_bounce": int(r.get("n_skip_bounce") or 0),
        "n_skip_burst": int(r.get("n_skip_burst") or 0),
        "n_enter_soft": int(r.get("n_enter_soft") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "vs_old_pct": round(100.0 * eq / OLD_TARGET, 4),
        "blew": bool(r.get("blew")),
        "min_eq": float(r.get("min_eq") or 0),
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {
            "label": lab,
            "ov": ov,
            "error": str(e),
            "equity_end": 0.0,
            "dd": 99.0,
            "blew": True,
            "stopped_min_eq": True,
            "n_enter": 0,
            "sl_rate_pct": 99,
        }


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
    workers = min(int(os.environ.get("BT_WORKERS") or 4), n)
    print(
        f"DENSE lever precise1m | jobs={n} workers={workers} | "
        f"one-idea density-preserving ablation | old≈{OLD_TARGET:,.0f}",
        flush=True,
    )

    rows = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))) as ex:
        futs = {ex.submit(_job, it): it[0] for it in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"ent={row.get('n_enter')} sl%={row.get('sl_rate_pct')} "
                f"stop={row.get('stopped_min_eq_day')} err={row.get('error')}",
                flush=True,
            )

    def alive(r):
        return (not r.get("stopped_min_eq")) and (not r.get("blew")) and float(r.get("equity_end") or 0) >= 200

    def score(r):
        eq = float(r.get("equity_end") or 0)
        slr = float(r.get("sl_rate_pct") or 50)
        ent = int(r.get("n_enter") or 0)
        pen = 0.0 if alive(r) else 1e9
        return eq - 20.0 * slr + 0.01 * ent - pen

    ranked = sorted(rows, key=score, reverse=True)
    survivors = [r for r in ranked if alive(r)]
    best = survivors[0] if survivors else ranked[0]
    payload = {
        "tag": TAG,
        "thesis": "density-preserving one-lever ablation; no calendar thr grids",
        "old_target": OLD_TARGET,
        "survivors": survivors,
        "best": best,
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        "precise1m | dense 8slot mid | ONE lever each | anti-overfit",
        "",
        f"{'label':<28} {'eq':>10} {'dd%':>6} {'ent':>6} {'sl%':>6} {'stop':>12}",
        "-" * 78,
    ]
    for r in ranked:
        stop = r.get("stopped_min_eq_day") or ("OK" if alive(r) else "-")
        lines.append(
            f"{str(r.get('label')):<28} "
            f"{float(r.get('equity_end') or 0):10.1f} "
            f"{float(r.get('dd') or 0):6.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{float(r.get('sl_rate_pct') or 0):6.1f} "
            f"{str(stop):>12}"
        )
    lines.append("")
    lines.append(f"survivors={len(survivors)} {[x.get('label') for x in survivors]}")
    lines.append(
        f"BEST {best.get('label')} eq={best.get('equity_end')} sl%={best.get('sl_rate_pct')} "
        f"ent={best.get('n_enter')} stop={best.get('stopped_min_eq_day')} ov={best.get('ov')}"
    )
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
