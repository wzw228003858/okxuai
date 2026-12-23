#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2021 死亡段下钻重测：offline 用本地 30m→15m→5m→1m（修级联后）.

Compare vs prior all-1H-fallback run that stopped ~2021-03-26 @43.8U.
Window: 2021-01-01 → 2021-04-15 (or stop_at_min_eq).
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
CEIL = datetime(2021, 4, 15, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
LABEL = "live_v0561_2021death_cascade"
OUT = FLOW / f"{LABEL}_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
DAILY = FLOW / f"{LABEL}_intrabar_eq{int(EQ0)}_daily.csv"
PRIOR = FLOW / "live_v0560_fsl10_2021now_intrabar_eq500.json"


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        "parity: v0.5.61 F_sl10 | 2021-death | offline cascade 30m→1m | "
        "stop_min_eq | compound eq*0.95/8 | no bull-block",
        flush=True,
    )
    print("loading panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    t0 = int(FLOOR.timestamp() * 1000)
    t1 = int(CEIL.timestamp() * 1000)
    maps = h18._trim(maps, t0 - TREND_PAD, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t < t1]
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"hours={len(stamps)} range={rng} eq0={EQ0}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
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
        daily_path=DAILY,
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
        fullbook_loss_frac=0.75,
        fullbook_loss_flat=True,
        fullbook_loss_hold_h=1.0,
        stop_at_min_eq=True,
    )
    n_by = dict(getattr(ib, "n_by_bar", {}) or {})
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    prior = {}
    if PRIOR.exists():
        try:
            prior = json.loads(PRIOR.read_text(encoding="utf-8"))
        except Exception:
            prior = {}

    summary = {
        "label": LABEL,
        "pack": "v0.5.61 F_sl10",
        "window": "2021death",
        "eq0": EQ0,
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
        "stopped_min_eq": r.get("stopped_min_eq"),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "daily_csv": str(DAILY),
        "range": rng,
        "vs_prior_all_fallback": {
            "prior_pnl": prior.get("pnl"),
            "prior_end": prior.get("equity_end"),
            "prior_dd": prior.get("dd"),
            "prior_fallback": prior.get("n_intrabar_fallback"),
            "prior_intrabar": prior.get("n_intrabar"),
            "prior_stop_day": prior.get("stopped_min_eq_day"),
        },
        "note": "offline cascade uses local 30m/15m/5m (2021Q1 present); 1m local starts 2022",
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    pnl = float(summary["pnl"] or 0)
    lines = [
        "=== 2021 death INTRABAR cascade fix (offline 30m→1m) ===",
        f"range={rng} eq0={EQ0}",
        f"pnl={pnl:+.1f} end={summary['equity_end']} dd={summary['dd']}% "
        f"win={summary['win_exit_pct']}%",
        f"enter={summary['n_enter']} tp={summary['n_tp']} sl={summary['n_sl']}",
        f"intrabar={summary['n_intrabar']} fallback={summary['n_intrabar_fallback']} "
        f"by_bar={n_by}",
        f"stopped_min_eq={summary['stopped_min_eq']} day={summary['stopped_min_eq_day']}",
        f"PRIOR(all 1H fb): pnl={prior.get('pnl')} end={prior.get('equity_end')} "
        f"fb={prior.get('n_intrabar_fallback')}/{prior.get('n_intrabar')} "
        f"stop={prior.get('stopped_min_eq_day')}",
        f"daily={DAILY}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
