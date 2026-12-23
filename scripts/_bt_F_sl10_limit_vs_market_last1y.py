#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 last1y coarse (no drill): 限价触价(exit_slip=0) vs 市价(+15bp).

Live OCO: ordPx=trigger (limit). BT proxy on 1H (SL-before-TP if dual):
  limit  → fill at TP/SL trigger
  market → fill at trigger ± 15bp adverse

Compound; deny ON; min_list_age 30d; NO intrabar.
"""
from __future__ import annotations

import gc
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = 500.0
MAX_SLOTS = 8
MELT = 0.17
FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_limit_vs_market_last1y_coarse"
OUT_JSON = FLOW / f"{TAG}.json"
OUT_TXT = FLOW / f"{TAG}.txt"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"

_WORKER: dict = {}


def _load_deny() -> set[str]:
    if not DENY_PATH.exists():
        return set()
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    out: set[str] = set()
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init() -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    print("load panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    keep = last - 365 * bt.DAY_MS + bt.HOUR_MS
    maps = h18._trim(maps, keep - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep <= t <= last]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["deny"] = _load_deny()
    print(
        f"stamps={len(stamps)} deny={len(_WORKER['deny'])} coarse=1H",
        flush=True,
    )


def _run(label: str, exit_slip: float) -> dict:
    maps = _WORKER["maps"]
    stamps = list(_WORKER["stamps"])
    deny = set(_WORKER["deny"])
    gc.collect()
    t0 = time.time()
    print(f"=== {label} exit_slip={exit_slip} ===", flush=True)
    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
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
        entry_block_last_sec=480,
        intrabar=None,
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
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(exit_slip),
    )
    elapsed = time.time() - t0
    out = {
        "label": label,
        "exit_slip": float(exit_slip),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_skip_young": r.get("n_skip_young"),
        "blew": r.get("blew"),
        "elapsed_sec": round(elapsed, 1),
    }
    print(
        f"{label}: eq={out['equity_end']} pnl={out['pnl']} "
        f"dd={out['dd']} tp={out['n_tp']} sl={out['n_sl']} "
        f"sec={out['elapsed_sec']}",
        flush=True,
    )
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    _init()
    market_slip = float(a6.SLIP)
    rows = [
        _run("limit_at_trigger", 0.0),
        _run("market_like_slip", market_slip),
    ]
    lim, mkt = rows[0], rows[1]
    delta = {
        "pnl_limit_minus_market": (float(lim["pnl"] or 0) - float(mkt["pnl"] or 0)),
        "eq_limit_minus_market": (
            float(lim["equity_end"] or 0) - float(mkt["equity_end"] or 0)
        ),
        "dd_limit_minus_market": (float(lim["dd"] or 0) - float(mkt["dd"] or 0)),
    }
    payload = {
        "tag": TAG,
        "eq0": EQ0,
        "window": "last1y",
        "coarse": True,
        "note": (
            "1H SL-before-TP; no drill. "
            "limit=exit_slip0; market=+15bp. Live tp_sl_limit_ord=true."
        ),
        "rows": rows,
        "delta": delta,
        "parity": {
            "aligned": [
                "compound eq*0.95/8",
                "deny + min_list_age 30d",
                "displace ON",
                "melt 17%",
            ],
            "gap": [
                "no 1m drill (user)",
                "BT 1H open24 vs live ticker",
                "limit miss not modeled",
            ],
        },
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        TAG,
        f"limit eq={lim['equity_end']} pnl={lim['pnl']} dd={lim['dd']}",
        f"market eq={mkt['equity_end']} pnl={mkt['pnl']} dd={mkt['dd']}",
        f"delta pnl(limit-market)={delta['pnl_limit_minus_market']}",
        f"delta eq={delta['eq_limit_minus_market']} dd={delta['dd_limit_minus_market']}",
    ]
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
