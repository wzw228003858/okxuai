#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live F last-1y compound BT; IntraBar http_workers=6 (BT_WORKERS).

Parity vs recommend_F_sl10.json:
  8slot, TP3/SL10, hold18, no window, min_abs_ret=10%,
  deny/cool OFF, SL inst cool 1h, consec SL 3→12h flat,
  compound eq*0.95/8, intrabar 30m→…→1s drill-down.
"""
from __future__ import annotations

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
MAX_SLOTS = int(os.environ.get("BT_SLOTS") or 8)
WORKERS = int(os.environ.get("BT_WORKERS") or 6)
CONSEC_SL_CAP = int(os.environ.get("BT_CONSEC_SL_CAP") or 3)
CONSEC_SL_COOL_H = float(os.environ.get("BT_CONSEC_SL_COOL_H") or 12)
CONSEC_SL_FLAT = os.environ.get("BT_CONSEC_SL_FLAT", "1").lower() in {"1", "true", "yes", "on"}


def main() -> int:
    out, txt, daily, loss = h18._paths_for_eq0(EQ0)
    # distinguish slots in filename when not 8
    if MAX_SLOTS != 8:
        tag = f"eq{int(round(EQ0))}_{MAX_SLOTS}slot"
        base = ROOT / "runs" / "bt_flows" / f"live_{MAX_SLOTS}slot_hold18_last1y_{tag}"
        out = Path(str(base) + ".json")
        txt = Path(str(base) + ".txt")
        daily = Path(str(base) + "_daily.csv")
        loss = Path(str(base) + "_loss_days.json")
    elif abs(EQ0 - 500.0) > 1e-9:
        # _paths_for_eq0 already tags eq
        pass

    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = last - 365 * bt.DAY_MS
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"jobs=1 workers={WORKERS} (intrabar http) "
        f"hours={len(stamps)} insts={len(maps)} range={rng} "
        f"eq0={EQ0} slots={MAX_SLOTS}",
        flush=True,
    )

    print(
        f"run COMPOUND eq0={EQ0:g} slots={MAX_SLOTS} no topup…",
        flush=True,
    )
    bt.GATES["min_abs_ret"] = 0.10
    intrabar = IntraBarResolver(
        offline=False, keep_from_ms=int(t0), http_workers=WORKERS
    )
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
        intrabar=intrabar,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=CONSEC_SL_CAP,
        consec_sl_cool_h=CONSEC_SL_COOL_H,
        consec_sl_flat=CONSEC_SL_FLAT,
    )
    daily_rows = list(r.get("daily") or [])
    active = h18._active_daily(daily_rows)
    slim = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g} no topup",
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "peak": max((float(d.get("peak") or 0) for d in daily_rows), default=0),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "range": r.get("range") or rng,
        "blew": r.get("blew"),
        "last_active_day": active[-1]["day"] if active else None,
        "topup_sum": r.get("topup_sum") or 0,
        "n_skip_sl_cool": r.get("n_skip_sl_cool"),
        "n_skip_consec": r.get("n_skip_consec"),
        "n_consec_flat": r.get("n_consec_flat"),
        "n_flat_legs": r.get("n_flat_legs"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "equity0": EQ0,
        "max_slots": MAX_SLOTS,
        "workers": WORKERS,
        "consec_sl_cap": CONSEC_SL_CAP,
        "consec_sl_cool_h": CONSEC_SL_COOL_H,
        "consec_sl_flat": CONSEC_SL_FLAT,
        "min_abs_ret": 0.10,
        "intrabar": "30m→15m→5m→1m→30s→1s",
    }
    loss_rep = h18._analyze_loss_days(active, maps)
    loss.write_text(json.dumps(loss_rep, ensure_ascii=False, indent=2), encoding="utf-8")
    h18._write_report(
        slim=slim,
        loss_rep=loss_rep,
        out=out,
        txt=txt,
        daily_path=daily,
        title=f"live_{MAX_SLOTS}slot_hold18_last1y COMPOUND eq0={EQ0:g}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
