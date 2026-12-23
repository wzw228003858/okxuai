#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/B: fullbook_loss ON vs OFF · 2021→今 · 下钻级联 · 每日权益.

Pack v0.5.61 F_sl10 (no bull-block): anytime8 TP3/SL10 hold18 melt17
  top3_all_abs + displace; compound eq*0.95/8; stop_at_min_eq
  A: fullbook 0.75 hold1h  B: fullbook OFF
"""
from __future__ import annotations

import gc
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"fullbook_ab_2021now_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

VARIANTS = (
    ("fullbook_on", True, 0.75, 1.0),
    ("fullbook_off", False, 0.0, 0.0),
)


def _run(maps, stamps, *, label: str, on: bool, frac: float, hold_h: float) -> dict:
    daily = FLOW / f"fullbook_ab_{label}_2021now_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"\n=== RUN {label} fullbook={on} frac={frac} hold_h={hold_h} ===", flush=True)
    print(f"daily→{daily}", flush=True)
    t0 = int(stamps[0])
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = 0.10
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=t0,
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
        require_top_n_all_abs=True,
        fullbook_loss_frac=float(frac),
        fullbook_loss_flat=bool(on),
        fullbook_loss_hold_h=float(hold_h),
        stop_at_min_eq=True,
    )
    n_by = dict(getattr(ib, "n_by_bar", {}) or {})
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "fullbook_on": on,
        "fullbook_loss_frac": frac,
        "fullbook_loss_hold_h": hold_h,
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
        "range": r.get("range"),
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        "parity: v0.5.61 F_sl10 | 2021→now | intrabar cascade | "
        "A/B fullbook ON vs OFF | compound | stop_min_eq | no bull-block",
        flush=True,
    )
    print("loading panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = int(FLOOR.timestamp() * 1000)
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    del stamps_all
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"hours={len(stamps)} range={rng} eq0={EQ0} jobs=2 sequential", flush=True)

    rows: list[dict] = []
    for label, on, frac, hold_h in VARIANTS:
        rows.append(_run(maps, stamps, label=label, on=on, frac=frac, hold_h=hold_h))

    on_r = next(x for x in rows if x["label"] == "fullbook_on")
    off_r = next(x for x in rows if x["label"] == "fullbook_off")
    delta_pnl = float(off_r["pnl"] or 0) - float(on_r["pnl"] or 0)
    summary = {
        "window": "2021now",
        "range": rng,
        "eq0": EQ0,
        "pack": "v0.5.61 F_sl10",
        "variants": rows,
        "delta_off_minus_on_pnl": round(delta_pnl, 2),
        "parity": {
            "aligned": [
                "full universe",
                "compound eq*0.95/8",
                "intrabar 30m→1m cascade offline",
                "top3 all abs",
                "displace",
                "melt17",
                "no bull-block",
                "stop_at_min_eq",
            ],
            "approx": ["no hist Top250", "1m sparse before 2022→use 30m/15m/5m"],
        },
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== fullbook ON vs OFF · INTRABAR 2021→今 ===",
        f"range={rng} eq0={EQ0}",
        "",
        f"ON : pnl={float(on_r['pnl'] or 0):+.1f} end={on_r['equity_end']} "
        f"dd={on_r['dd']}% win={on_r['win_exit_pct']}% "
        f"ent={on_r['n_enter']} trip={on_r['n_fullbook_trip']} "
        f"fb={on_r['n_intrabar_fallback']}/{on_r['n_intrabar']} "
        f"stop={on_r['stopped_min_eq_day']}",
        f"     daily={on_r['daily_csv']}",
        f"OFF: pnl={float(off_r['pnl'] or 0):+.1f} end={off_r['equity_end']} "
        f"dd={off_r['dd']}% win={off_r['win_exit_pct']}% "
        f"ent={off_r['n_enter']} trip={off_r['n_fullbook_trip']} "
        f"fb={off_r['n_intrabar_fallback']}/{off_r['n_intrabar']} "
        f"stop={off_r['stopped_min_eq_day']}",
        f"     daily={off_r['daily_csv']}",
        f"Δ(OFF−ON) pnl={delta_pnl:+.1f}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
