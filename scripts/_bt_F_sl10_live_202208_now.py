#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recommend_F_sl10 live pack: 2022-08-01 → panel last.

User-specified window (not default r12+last1y).
Compound eq*0.95/8 · seed 500 · daily equity CSV · intrabar TP/SL resolve.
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

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
COARSE = os.environ.get("BT_COARSE", "").strip() in {"1", "true", "yes"}
FLOOR = datetime(2022, 8, 1, tzinfo=BJ)
CFG = ROOT / "runs" / "recommend_F_sl10.json"
TAG = f"F_sl10_live_202208_now_eq{int(EQ0)}" + ("_coarse" if COARSE else "")
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
DAILY = FLOW / f"{TAG}_daily.csv"


def main() -> int:
    t_floor = int(FLOOR.timestamp() * 1000)
    print("loading full USDT-SWAP 1H panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    if not stamps_all:
        print("no hour stamps", flush=True)
        return 2
    last = stamps_all[-1]
    t0 = max(t_floor, int(stamps_all[0]))
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    del stamps_all
    gc.collect()
    if len(stamps) < 48:
        print(f"too few stamps after trim: {len(stamps)}", flush=True)
        return 2
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    n_inst = len(maps)

    # Live pack gates (recommend_F_sl10)
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30

    print(
        f"range={rng} hours={len(stamps)} inst={n_inst} eq0={EQ0} "
        f"melt={MELT:.0%} min_abs={bt.GATES['min_abs_ret']:.0%} "
        f"displace=ON coarse={COARSE}",
        flush=True,
    )
    print(
        f"jobs=1 workers=1 (single-window simulate; intrabar http_workers=1)",
        flush=True,
    )

    ib = None
    if not COARSE:
        ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
        ib.drop_cache_daily = False

    FLOW.mkdir(parents=True, exist_ok=True)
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
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
    )

    slim = {
        k: r.get(k)
        for k in (
            "pnl",
            "equity_end",
            "ret_pct",
            "dd",
            "min_eq",
            "peak",
            "n_enter",
            "n_tp",
            "n_sl",
            "n_maxhold",
            "win_exit_pct",
            "n_day_melt",
            "n_day_melt_unfreeze",
            "n_skip_day_melt",
            "n_skip_consec",
            "n_consec_flat",
            "n_skip_displace",
            "blew",
            "range",
        )
    }
    slim["sizing"] = f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}"
    slim["range"] = rng
    slim["n_inst"] = n_inst
    slim["n_hours"] = len(stamps)
    slim["n_days"] = len(r.get("daily") or [])

    report = {
        "name": "F_sl10_live_202208_now",
        "config_source": str(CFG),
        "sizing": slim["sizing"],
        "parity": {
            "aligned": (
                "8slot anytime no-window TP3%/SL10% hold18 Top5 "
                "min_abs5% disp8% min_vol20m open24 freeze-hour "
                "displace ON sl_cool1h consec3→12h_flat "
                "deny/cool/funding OFF melt17% 不跨日 block-only compound"
            ),
            "approx": (
                "no historical ticker Top250 snapshots → "
                "full-universe open24 + min_vol→Top250 (same as live BT path); "
                "fill at hour open (1H open) not live ticker last"
            ),
            "intrabar": (
                "off (1H SL-before-TP coarse)"
                if COARSE
                else "30m→15m→5m→1m then 30s→1s on TP+SL conflict"
            ),
            "window": "user: 2022-08-01 → panel last (not default r12+last1y)",
            "universe": f"local USDT-SWAP 1H n={n_inst}",
        },
        "result": slim,
        "daily_csv": str(DAILY),
        "daily_n": slim["n_days"],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== F_sl10 live pack 2022-08→now (eq0={EQ0}) ===",
        f"range: {rng}  hours={len(stamps)} inst={n_inst} coarse={COARSE}",
        f"pnl={float(slim.get('pnl') or 0):+.1f} end={float(slim.get('equity_end') or 0):.1f} "
        f"ret={slim.get('ret_pct')}% dd={slim.get('dd')}% min={slim.get('min_eq')}",
        f"enter={slim.get('n_enter')} tp={slim.get('n_tp')} sl={slim.get('n_sl')} "
        f"maxhold={slim.get('n_maxhold')} melt={slim.get('n_day_melt')} "
        f"displace_skip={slim.get('n_skip_displace')}",
        f"daily: {DAILY}  days={slim['n_days']}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
