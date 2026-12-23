#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y intrabar: live pack + melt17% 不跨日 + full_flat on trigger."""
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
MELT = 0.17
TAG = f"live_melt17_full_last1y_eq{int(EQ0)}"
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
DAILY = FLOW / f"{TAG}_daily.csv"
CFG = ROOT / "runs" / "recommend_F_sl10.json"


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )

    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = False
    bt.GATES["min_abs_ret"] = 0.10

    print(
        f"intrabar last-1y eq0={EQ0} melt={MELT:.0%} full_flat range={rng}",
        flush=True,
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
        daily_path=DAILY,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="full_flat",
    )
    try:
        ib.drop_cache()
    except Exception:
        pass

    slim = {k: r.get(k) for k in (
        "pnl", "equity_end", "ret_pct", "dd", "min_eq", "peak",
        "n_enter", "n_tp", "n_sl", "n_maxhold", "win_exit_pct",
        "n_day_melt", "n_day_melt_unfreeze", "n_skip_day_melt",
        "n_melt_flat_events", "n_melt_flat_legs",
        "n_skip_consec", "n_consec_flat", "blew", "range",
    )}
    slim["sizing"] = f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}"
    slim["range"] = rng

    report = {
        "name": "live_pack_melt17_full_flat",
        "config_source": str(CFG),
        "sizing": slim["sizing"],
        "parity": {
            "aligned": (
                "8slot anytime no-window TP3/SL10 hold18 min_abs10% "
                "sl_cool1h consec3→12h_flat deny/cool/funding OFF compound"
            ),
            "bt_only": "melt trigger full_flat (live v0.5.56 still block-only entries)",
            "melt": f"{MELT:.0%} 不跨日 MTM totalEq",
            "intrabar": "1m→30s→1s on TP+SL conflict",
            "window": "last-1y only",
        },
        "result": slim,
        "daily_csv": str(DAILY),
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== live pack + melt17% full_flat (eq0={EQ0}) ===",
        f"range: {rng}",
        f"pnl={float(slim.get('pnl') or 0):+.1f} end={float(slim.get('equity_end') or 0):.1f} "
        f"dd={slim.get('dd')}% min={slim.get('min_eq')}",
        f"enter={slim.get('n_enter')} tp={slim.get('n_tp')} sl={slim.get('n_sl')} "
        f"melt={slim.get('n_day_melt')} flat_ev={slim.get('n_melt_flat_events')} "
        f"flat_legs={slim.get('n_melt_flat_legs')}",
        f"daily: {DAILY}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
