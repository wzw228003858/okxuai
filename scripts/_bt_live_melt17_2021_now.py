#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2021-01-01 → now: live pack + melt17% 不跨日 (block only) + daily equity CSV.

User-specified window (not default r12+last1y). Compound eq*0.95/8.
Intrabar resolve when TP+SL both touch.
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
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
TOPUP = float(os.environ.get("BT_TOPUP") or 0.0)
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
COARSE = os.environ.get("BT_COARSE", "").strip() in {"1", "true", "yes"}
_tag_bits = [f"live_melt17_block_2021now_eq{int(EQ0)}"]
if TOPUP > 0:
    _tag_bits.append(f"topup{int(TOPUP)}")
if COARSE:
    _tag_bits.append("coarse")
TAG = "_".join(_tag_bits)
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
DAILY = FLOW / f"{TAG}_daily.csv"
CFG = ROOT / "runs" / "recommend_F_sl10.json"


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
    print(
        f"range={rng} hours={len(stamps)} inst={n_inst} eq0={EQ0} "
        f"melt={MELT:.0%} block topup={TOPUP:g} coarse={COARSE}",
        flush=True,
    )

    ib = None
    if not COARSE:
        ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
        ib.drop_cache_daily = False
    bt.GATES["min_abs_ret"] = 0.10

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
        topup_floor=TOPUP,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
    )
    if ib is not None:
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
        "topup_floor", "n_topup", "topup_sum", "capital_in", "net_vs_capital",
    )}
    slim["sizing"] = (
        f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}"
        + (f" topup_floor={TOPUP:g}" if TOPUP > 0 else "")
    )
    slim["range"] = rng
    slim["n_inst"] = n_inst
    slim["n_hours"] = len(stamps)

    report = {
        "name": "live_pack_melt17_block_2021_now"
        + (f"_topup{int(TOPUP)}" if TOPUP > 0 else ""),
        "config_source": str(CFG),
        "sizing": slim["sizing"],
        "parity": {
            "aligned": (
                "8slot anytime no-window TP3/SL10 hold18 min_abs10% "
                "sl_cool1h consec3→12h_flat deny/cool/funding OFF "
                "melt17% 不跨日 block-only compound"
            ),
            "approx": (
                "no historical ticker Top250 snapshots → "
                "full-universe open24 + min_vol gate (same as other BTs)"
            ),
            "bt_only": (
                f"day-end topup to {TOPUP:g} when mtm < floor (not live)"
                if TOPUP > 0
                else "no topup"
            ),
            "intrabar": (
                "off (1H SL-before-TP coarse)"
                if COARSE
                else "30m→15m→5m→1m then 30s→1s on TP+SL conflict"
            ),
            "window": "user: 2021-01-01 → panel last (not default r12+last1y)",
            "universe": f"local USDT-SWAP 1H n={n_inst}",
        },
        "result": slim,
        "daily_csv": str(DAILY),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== live pack + melt17% block 2021→now (eq0={EQ0} topup={TOPUP:g}) ===",
        f"range: {rng}  hours={len(stamps)} inst={n_inst} coarse={COARSE}",
        f"pnl={float(slim.get('pnl') or 0):+.1f} end={float(slim.get('equity_end') or 0):.1f} "
        f"dd={slim.get('dd')}% min={slim.get('min_eq')}",
        f"topup_sum={slim.get('topup_sum')} n_topup={slim.get('n_topup')} "
        f"capital_in={slim.get('capital_in')} net_vs_capital={slim.get('net_vs_capital')}",
        f"enter={slim.get('n_enter')} tp={slim.get('n_tp')} sl={slim.get('n_sl')} "
        f"maxhold={slim.get('n_maxhold')} melt={slim.get('n_day_melt')} "
        f"unfrz={slim.get('n_day_melt_unfreeze')}",
        f"daily: {DAILY}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
