#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""min_abs_ret sweep · 2021-04 · cascade intrabar · compound.

Rest: v0.5.62 F_sl10 (displace, melt17, consec SL, top3_all OFF, fullbook OFF).
THRS default: 5,8,10,12,14,15,16,18,20 (pct) — 5/8 for 「放宽」, 10-20 per ask.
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
FLOW = ROOT / "runs" / "bt_flows"
BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
YM = "2021apr"
# percent points
THRS_PCT = tuple(
    float(x)
    for x in (
        os.environ.get("BT_MINABS_SWEEP") or "5,8,10,12,14,15,16,18,20"
    ).split(",")
    if str(x).strip()
)
OUT = FLOW / f"minabs_sweep_{YM}_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
N_WORKERS = int(
    os.environ.get("BT_WORKERS")
    or max(1, min(6, (os.cpu_count() or 4) - 2, len(THRS_PCT)))
)


def _job(min_abs_pct: float) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "16")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    min_abs = float(min_abs_pct) / 100.0
    tag = f"minabs{int(round(min_abs_pct)):02d}"
    daily = FLOW / f"minabs_{tag}_{YM}_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"[{tag}] start min_abs_ret={min_abs:.2f}", flush=True)

    t0_dt = datetime(2021, 4, 1, tzinfo=BJ)
    t1_dt = datetime(2021, 5, 1, tzinfo=BJ)
    t0 = int(t0_dt.timestamp() * 1000)
    t1 = int(t1_dt.timestamp() * 1000)
    trend_pad = 250 * bt.DAY_MS

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - trend_pad, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t < t1]
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"[{tag}] hours={len(stamps)} range={rng}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = min_abs
    # max stays live 30%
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
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        fullbook_loss_frac=0.0,
        fullbook_loss_flat=False,
        fullbook_loss_hold_h=0.0,
        stop_at_min_eq=True,
    )
    n_by = dict(getattr(ib, "n_by_bar", {}) or {})
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    out = {
        "min_abs_pct": float(min_abs_pct),
        "min_abs_ret": min_abs,
        "range": rng,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_by_bar": n_by,
        "n_day_melt": r.get("n_day_melt"),
        "stopped_min_eq": r.get("stopped_min_eq"),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "daily_csv": str(daily),
    }
    print(
        f"[{tag}] DONE pnl={float(out['pnl'] or 0):+.1f} end={out['equity_end']} "
        f"dd={out['dd']}% ent={out['n_enter']}",
        flush=True,
    )
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        f"parity: min_abs sweep | 2021-04 | cascade | compound | "
        f"jobs={len(THRS_PCT)} workers={N_WORKERS} eq0={EQ0} "
        f"thrs_pct={list(THRS_PCT)} | top3_all OFF fullbook OFF",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=N_WORKERS) as ex:
        futs = {ex.submit(_job, p): p for p in THRS_PCT}
        for fut in as_completed(futs):
            rows.append(fut.result())
    ordered = sorted(rows, key=lambda r: float(r["min_abs_pct"]))
    summary = {
        "window": "2021-04",
        "eq0": EQ0,
        "parallel_workers": N_WORKERS,
        "thrs_pct": list(THRS_PCT),
        "combos": ordered,
        "baseline_live": 10.0,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== min_abs_ret sweep · 2021-04 INTRABAR ===",
        f"eq0={EQ0} workers={N_WORKERS} max_abs=30% (fixed) gates=v0.5.62",
        f"{'min%':>5} {'pnl':>10} {'end':>10} {'dd%':>6} {'win%':>5} "
        f"{'ent':>5} {'tp':>5} {'sl':>4} {'fbk':>4}",
    ]
    for r in ordered:
        mark = "*" if float(r["min_abs_pct"]) == 10.0 else " "
        lines.append(
            f"{float(r['min_abs_pct']):5.0f}{mark} "
            f"{float(r['pnl'] or 0):+10.1f} {float(r['equity_end'] or 0):10.1f} "
            f"{float(r['dd'] or 0):6.1f} {float(r['win_exit_pct'] or 0):5.1f} "
            f"{int(r['n_enter'] or 0):5d} {int(r['n_tp'] or 0):5d} "
            f"{int(r['n_sl'] or 0):4d} {int(r['n_intrabar_fallback'] or 0):4d}"
        )
    best = max(ordered, key=lambda r: float(r.get("pnl") or -1e99))
    lines.append(
        f"best_pnl: min_abs={best['min_abs_pct']:.0f}% "
        f"pnl={float(best['pnl'] or 0):+.1f} end={best['equity_end']}"
    )
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
        sys.stdout.buffer.write(b"\n")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
