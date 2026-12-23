#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""4-way A/B · 2021年1月 · 下钻级联 · 4进程并行.

Axes:
  fullbook_loss  ON (0.75@1h) / OFF
  require_top_n_all_abs ON / OFF
Else: v0.5.61 F_sl10 (displace, melt17, consec SL, no bull-block, compound).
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
OUT = FLOW / f"gate2x2_2021jan_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, fullbook_on, top3_all_abs)
COMBOS = (
    ("fb0_top0", False, False),
    ("fb0_top1", False, True),
    ("fb1_top0", True, False),
    ("fb1_top1", True, True),  # live-like both on
)


def _job(label: str, fullbook_on: bool, top3_all: bool) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "16")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    daily = FLOW / f"gate2x2_{label}_2021jan_intrabar_eq{int(EQ0)}_daily.csv"
    print(
        f"[{label}] start fullbook={fullbook_on} top3_all_abs={top3_all}",
        flush=True,
    )

    t0_dt = datetime(2021, 1, 1, tzinfo=BJ)
    t1_dt = datetime(2021, 2, 1, tzinfo=BJ)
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
    print(f"[{label}] hours={len(stamps)} range={rng}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = 0.10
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
        require_top_n_all_abs=bool(top3_all),
        fullbook_loss_frac=0.75 if fullbook_on else 0.0,
        fullbook_loss_flat=bool(fullbook_on),
        fullbook_loss_hold_h=1.0 if fullbook_on else 0.0,
        stop_at_min_eq=True,
    )
    n_by = dict(getattr(ib, "n_by_bar", {}) or {})
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    out = {
        "label": label,
        "fullbook_on": fullbook_on,
        "require_top_n_all_abs": top3_all,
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
        "n_fullbook_trip": r.get("n_fullbook_trip"),
        "n_skip_fullbook": r.get("n_skip_fullbook"),
        "n_day_melt": r.get("n_day_melt"),
        "stopped_min_eq": r.get("stopped_min_eq"),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "daily_csv": str(daily),
    }
    print(
        f"[{label}] DONE pnl={float(out['pnl'] or 0):+.1f} end={out['equity_end']} "
        f"dd={out['dd']}% ent={out['n_enter']} trip={out['n_fullbook_trip']}",
        flush=True,
    )
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        f"parity: gate 2x2 | 2021-01 | cascade | compound | jobs=4 workers=4 eq0={EQ0}",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = {
            ex.submit(_job, lab, fb, top): lab for lab, fb, top in COMBOS
        }
        for fut in as_completed(futs):
            rows.append(fut.result())
    by = {r["label"]: r for r in rows}
    ordered = [by[lab] for lab, _, _ in COMBOS if lab in by]
    # live-like = fb1_top1
    live = by.get("fb1_top1") or {}
    summary = {
        "window": "2021-01",
        "eq0": EQ0,
        "parallel_workers": 4,
        "combos": ordered,
        "live_like": "fb1_top1",
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== 2x2 fullbook x top3_all_abs · 2021-01 INTRABAR (parallel) ===",
        f"eq0={EQ0} workers=4",
        f"{'label':10s} {'fb':>3} {'top3':>4} {'pnl':>10} {'end':>10} {'dd%':>6} "
        f"{'win%':>5} {'ent':>5} {'tp':>5} {'sl':>4} {'trip':>4}",
    ]
    for r in ordered:
        lines.append(
            f"{r['label']:10s} {int(r['fullbook_on']):>3} "
            f"{int(r['require_top_n_all_abs']):>4} "
            f"{float(r['pnl'] or 0):+10.1f} {float(r['equity_end'] or 0):10.1f} "
            f"{float(r['dd'] or 0):6.1f} {float(r['win_exit_pct'] or 0):5.1f} "
            f"{int(r['n_enter'] or 0):5d} {int(r['n_tp'] or 0):5d} "
            f"{int(r['n_sl'] or 0):4d} {int(r['n_fullbook_trip'] or 0):4d}"
        )
    if live:
        lines.append(
            f"live-like fb1_top1: pnl={float(live.get('pnl') or 0):+.1f} "
            f"end={live.get('equity_end')} daily={live.get('daily_csv')}"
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
