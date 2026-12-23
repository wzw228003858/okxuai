#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: ls3f board rank lookback hours (open/open-Nh) — 2021→今.

Liquidity vol still 24h Top250; only ranking window changes.
Gate min_abs_ret/max still on the Nh return (same 10%~30%).
24h = live open24.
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
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
FLOOR = datetime(2021, 1, 1, tzinfo=BJ)
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_ls3f_rank_h_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# ranking lookback hours (24 = 现网)
RANK_HS = (4, 6, 8, 12, 18, 24)

_WORKER: dict = {}


def _init(t0: int, last: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _job(rank_h: int) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    bt.GATES["min_abs_ret"] = 0.10
    rh = int(rank_h)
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
        intrabar=None,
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
        board_displace_filter=False,
        loss_day_streak_cap=3,
        loss_day_streak_flat=True,
        board_rank_h=rh,
    )
    return {
        "window": "2021now",
        "label": f"rank_{rh}h",
        "board_rank_h": rh,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = int(FLOOR.timestamp() * 1000)
    del maps, stamps_all
    gc.collect()

    specs = list(RANK_HS)
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(16, cpu - 2)), len(specs)))
    print(
        f"parity: ls3f anytime8 TP3/SL10 hold18 melt10 soft2×0.5 ls3flat | "
        f"board rank_h sweep (vol仍24h) | 2021→now | "
        f"aligned=[full universe, compound] approx=[coarse 1H; gate仍10%~30% on Nh]",
        flush=True,
    )
    print(f"jobs={len(specs)} workers={workers} eq0={EQ0} rank_h={list(RANK_HS)}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, h): h for h in specs}
        for fut in as_completed(futs):
            h = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL rank_{h}h: {e}", flush=True)
                continue
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"dd={row['dd']}% end={row['equity_end']} "
                f"enter={row.get('n_enter')} long={row.get('n_enter_long')} "
                f"win={row.get('win_exit_pct')}",
                flush=True,
            )

    rows.sort(key=lambda r: int(r.get("board_rank_h") or 0))
    base = next((r for r in rows if int(r.get("board_rank_h") or 0) == 24), None)

    lines = [
        "=== ls3f 榜单排名窗口 Nh（2021→今 粗测）===",
        "rank_Nh = open(t)/open(t-Nh); 流动性仍 24h Top250; 24h=现网",
        "gate min_abs 10%~30% 作用在 Nh 涨跌幅上",
        "",
    ]
    for r in rows:
        tag = " ←现网" if int(r.get("board_rank_h") or 0) == 24 else ""
        lines.append(
            f"  {r['label']:10s} pnl={float(r['pnl'] or 0):+12.1f} "
            f"dd={float(r['dd'] or 0):5.2f}% end={float(r['equity_end'] or 0):.2f} "
            f"enter={int(r.get('n_enter') or 0)} "
            f"long={int(r.get('n_enter_long') or 0)} "
            f"win={float(r.get('win_exit_pct') or 0):.1f}%{tag}"
        )
    if base:
        lines.append("")
        lines.append("== vs rank_24h ==")
        bp = float(base.get("pnl") or 0)
        bd = float(base.get("dd") or 0)
        for r in rows:
            if int(r.get("board_rank_h") or 0) == 24:
                continue
            lines.append(
                f"  {r['label']:10s} Δpnl={float(r.get('pnl') or 0) - bp:+12.1f} "
                f"Δdd={float(r.get('dd') or 0) - bd:+5.2f}pt"
            )

    text = "\n".join(lines) + "\n"
    payload = {
        "eq0": EQ0,
        "window": "2021now",
        "rank_hs": list(RANK_HS),
        "note": "vol universe still 24h; rank open/open-Nh; gate on Nh ret",
        "parity": {
            "aligned": ["ls3f pack", "full universe", "compound"],
            "approx": ["coarse 1H", "no hist Top250", "live still uses 24h ticker"],
        },
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
