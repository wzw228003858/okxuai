#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Intrabar: ls3f + ETH MA + 涨幅榜 12h（非现网 24h）2021→今 + 每日权益.

Parity note: live ticker still open24h; this is BT-only lookback Nh=12.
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
RANK_H = 12
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
LABEL = f"ls3f_eth_rank{RANK_H}h"
OUT = FLOW / f"live_{LABEL}_2021now_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
DAILY = FLOW / f"live_{LABEL}_2021now_intrabar_eq{int(EQ0)}_daily.csv"
BASE24 = FLOW / "live_ls3f_eth_2021now_intrabar_eq500.json"


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        f"parity: ls3f | ETH MA stack | board_rank_h={RANK_H} (BT-only; live=24h) | "
        "anytime8 TP3/SL10 hold18 melt10 soft2x0.5 ls3flat | "
        "aligned=[full universe, compound eq*0.95/8, intrabar path] "
        "approx=[no hist Top250; live still open24]",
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
    print(
        f"hours={len(stamps)} range={rng} eq0={EQ0} rank_h={RANK_H} daily→{DAILY}",
        flush=True,
    )
    if "ETH-USDT-SWAP" not in maps:
        print("FAIL: ETH-USDT-SWAP missing from panel", flush=True)
        return 2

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
        daily_loss_frac=0.10,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_soft_cap=2,
        daily_sl_soft_mult=0.5,
        trend_dir=True,
        trend_inst="ETH-USDT-SWAP",
        board_displace_filter=False,
        loss_day_streak_cap=3,
        loss_day_streak_flat=True,
        board_rank_h=RANK_H,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    ye: dict[str, float] = {}
    for row in r.get("daily") or []:
        d = str(row.get("day") or "")
        if len(d) >= 4 and row.get("mtm") is not None:
            ye[d[:4]] = float(row["mtm"])

    base = {}
    if BASE24.exists():
        try:
            base = json.loads(BASE24.read_text(encoding="utf-8"))
        except Exception:
            base = {}

    summary = {
        "label": LABEL,
        "window": "2021now",
        "eq0": EQ0,
        "trend_inst": "ETH-USDT-SWAP",
        "board_rank_h": RANK_H,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_day_melt": r.get("n_day_melt"),
        "n_day_sl_soft": r.get("n_day_sl_soft"),
        "n_skip_loss_streak": r.get("n_skip_loss_streak"),
        "n_hours_by_regime": r.get("n_hours_by_regime"),
        "year_end_mtm": ye,
        "daily_csv": str(DAILY),
        "range": r.get("range") or rng,
        "vs_rank24h_intrabar": {
            "pnl": base.get("pnl"),
            "dd": base.get("dd"),
            "equity_end": base.get("equity_end"),
            "n_enter": base.get("n_enter"),
        },
        "parity": {
            "aligned": [
                "ls3f live pack except rank lookback",
                "ETH trend_inst",
                "full universe",
                "compound eq*0.95/8",
                "intrabar dual-touch path",
            ],
            "approx": [
                "no hist Top250 snapshot",
                "live still open24h — rank12h is BT-only",
            ],
        },
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    b_pnl = float(base.get("pnl") or 0)
    b_dd = float(base.get("dd") or 0)
    pnl = float(summary["pnl"] or 0)
    dd = float(summary["dd"] or 0)
    lines = [
        f"=== ls3f ETH rank{RANK_H}h INTRABAR 2021→今 ===",
        f"range={summary['range']} eq0={EQ0} board_rank_h={RANK_H}",
        f"pnl={pnl:+.1f} end={summary['equity_end']} "
        f"dd={dd}% win={summary['win_exit_pct']}%",
        f"enter={summary['n_enter']} long={summary['n_enter_long']} "
        f"tp={summary['n_tp']} sl={summary['n_sl']} "
        f"intrabar={summary['n_intrabar']} fallback={summary['n_intrabar_fallback']}",
        f"vs rank24h_intrabar: pnl={b_pnl:+.1f} dd={b_dd}% "
        f"Δpnl={pnl - b_pnl:+.1f} Δdd={dd - b_dd:+.2f}pt",
        f"year_end_mtm={ye}",
        f"daily_csv={DAILY}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
