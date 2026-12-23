#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: ls3f + 止盈后同币冷却（分钟）扫参 — 仅 2021→今.

现网 = immediate（引擎内已有止盈后 +30s 再补仓）。
cool Nm = 该币止盈后 N 分钟内不重开（其它币仍可填空位）。
引擎用 tp_cool_h=N/60。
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
OUT = FLOW / f"live_ls3f_tp_cool_min_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# minutes after TP same-inst block; 0 = immediate (现网)
COOL_MINS = (0, 1, 2, 5, 10, 15, 20, 30, 45, 60)

_WORKER: dict = {}


def _label(m: int) -> str:
    return "immediate" if int(m) <= 0 else f"cool_{int(m)}m"


def _init(t0: int, last: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _job(cool_min: int) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    bt.GATES["min_abs_ret"] = 0.10
    mins = int(cool_min)
    if mins <= 0:
        mode, cool_h = "immediate", 0.0
    else:
        mode, cool_h = "cool", mins / 60.0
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
        tp_reentry=mode,
        tp_cool_h=cool_h,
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
    )
    return {
        "window": "2021now",
        "label": _label(mins),
        "tp_cool_min": mins,
        "tp_reentry": mode,
        "tp_cool_h": cool_h,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_skip_tp_reentry": r.get("n_skip_tp_reentry"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_day_sl_soft": r.get("n_day_sl_soft"),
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

    specs = list(COOL_MINS)
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(16, cpu - 2)), len(specs)))
    print(
        f"parity: ls3f anytime8 TP3/SL10 hold18 melt10 soft2×0.5 ls3flat "
        f"SL-cool1h | TP same-inst cool minutes | 2021→now only | "
        f"aligned=[full universe, compound] approx=[coarse 1H; sub-hour via +30s refill]",
        flush=True,
    )
    print(
        f"jobs={len(specs)} workers={workers} eq0={EQ0} "
        f"cool_min={list(COOL_MINS)}",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, m): m for m in specs}
        for fut in as_completed(futs):
            m = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {_label(m)}: {e}", flush=True)
                continue
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"dd={row['dd']}% end={row['equity_end']} "
                f"enter={row.get('n_enter')} skip_tp={row.get('n_skip_tp_reentry')} "
                f"win={row.get('win_exit_pct')}",
                flush=True,
            )

    rows.sort(key=lambda r: int(r.get("tp_cool_min") or 0))
    base = next((r for r in rows if int(r.get("tp_cool_min") or 0) == 0), None)

    lines = [
        "=== ls3f 止盈后同币冷却·分钟（2021→今 粗测）===",
        "immediate = 现网(+30s)；cool_Nm = 止盈后同币冷却 N 分钟",
        "",
    ]
    for r in rows:
        lines.append(
            f"  {r['label']:12s} pnl={float(r['pnl'] or 0):+12.1f} "
            f"dd={float(r['dd'] or 0):5.2f}% end={float(r['equity_end'] or 0):.2f} "
            f"enter={int(r.get('n_enter') or 0)} "
            f"skip_tp={int(r.get('n_skip_tp_reentry') or 0)} "
            f"win={float(r.get('win_exit_pct') or 0):.1f}%"
        )
    if base:
        lines.append("")
        lines.append("== vs immediate ==")
        bp = float(base.get("pnl") or 0)
        bd = float(base.get("dd") or 0)
        for r in rows:
            if int(r.get("tp_cool_min") or 0) == 0:
                continue
            lines.append(
                f"  {r['label']:12s} Δpnl={float(r.get('pnl') or 0) - bp:+12.1f} "
                f"Δdd={float(r.get('dd') or 0) - bd:+5.2f}pt"
            )

    text = "\n".join(lines) + "\n"
    payload = {
        "eq0": EQ0,
        "window": "2021now",
        "cool_mins": list(COOL_MINS),
        "parity": {
            "aligned": [
                "ls3f live pack",
                "full universe load_panel_wide",
                "compound eq*0.95/8",
                "tp_cool via fractional hours",
            ],
            "approx": [
                "coarse 1H no intrabar",
                "no hist Top250 snapshot",
                "sub-hour cool mainly affects t_hit+30s refill polls",
            ],
            "note": "user requested minute cools; 2021→now only",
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
