#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: ls3f 涨幅榜开多 vs 跌幅榜开多 (long_from_losers).

Windows: last1y + 2021→now. No intrabar.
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
OUT = FLOW / f"live_ls3f_long_from_losers_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# label, long_from_losers
VARIANTS = (
    ("ls3f_gainers_long", False),  # 现网：涨幅榜开多
    ("ls3f_losers_long", True),  # 实验：跌幅榜开多
)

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


def _job(payload: tuple) -> dict:
    win, label, from_losers = payload
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    bt.GATES["min_abs_ret"] = 0.10
    daily = FLOW / f"{label}_{win}_coarse_eq{int(EQ0)}_daily.csv"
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
        long_from_losers=bool(from_losers),
    )
    return {
        "window": win,
        "label": label,
        "long_from_losers": bool(from_losers),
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
        "n_day_sl_soft": r.get("n_day_sl_soft"),
        "n_skip_loss_streak": r.get("n_skip_loss_streak"),
        "range": r.get("range"),
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0_1y = int(last - 365 * bt.DAY_MS)
    t0_21 = int(FLOOR.timestamp() * 1000)
    del maps, stamps_all
    gc.collect()

    windows = (
        ("last1y", t0_1y),
        ("2021now", t0_21),
    )
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(16, cpu - 2)), 4))
    n_jobs = len(windows) * len(VARIANTS)
    print(
        f"jobs={n_jobs} workers={workers} eq0={EQ0} coarse "
        f"涨幅榜多 vs 跌幅榜多",
        flush=True,
    )

    rows: list[dict] = []
    for win, t0 in windows:
        specs = [(win, lab, fl) for lab, fl in VARIANTS]
        with ProcessPoolExecutor(
            max_workers=min(workers, len(specs)),
            initializer=_init,
            initargs=(t0, last),
        ) as ex:
            futs = {ex.submit(_job, s): s[1] for s in specs}
            for fut in as_completed(futs):
                lab = futs[fut]
                try:
                    row = fut.result()
                except Exception as e:
                    print(f"FAIL {win} {lab}: {e}", flush=True)
                    continue
                rows.append(row)
                print(
                    f"DONE {row['window']} {row['label']}: "
                    f"pnl={float(row['pnl'] or 0):+.1f} end={row['equity_end']} "
                    f"dd={row['dd']}% long_ent={row.get('n_enter_long')} "
                    f"win={row.get('win_exit_pct')}",
                    flush=True,
                )

    rows.sort(key=lambda r: (r.get("window") or "", r.get("label") or ""))
    payload = {
        "eq0": EQ0,
        "note": "long_from_losers=True → 多单从跌幅榜选（反转）；False=涨幅榜（动量，现网）",
        "approx": ["coarse 1H no intrabar", "full universe open24"],
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== ls3f 涨幅榜开多 vs 跌幅榜开多（粗测） ===",
        "gainers_long = 现网；losers_long = 跌幅榜里挑过 gate 的做多",
        "",
    ]
    for win, _ in windows:
        lines.append(f"-- {win} --")
        for r in rows:
            if r.get("window") != win:
                continue
            tag = "跌幅榜多" if r.get("long_from_losers") else "涨幅榜多"
            lines.append(
                f"  {tag:8s} {r['label']:22s} "
                f"pnl={float(r['pnl'] or 0):+12.1f} dd={r['dd']}% "
                f"end={r['equity_end']} long开={r.get('n_enter_long')} "
                f"胜出={r.get('win_exit_pct')}"
            )
        g = next(
            (x for x in rows if x.get("window") == win and not x.get("long_from_losers")),
            None,
        )
        l = next(
            (x for x in rows if x.get("window") == win and x.get("long_from_losers")),
            None,
        )
        if g and l:
            lines.append(
                f"  Δpnl(跌幅多-涨幅多)={float(l['pnl'] or 0) - float(g['pnl'] or 0):+.1f}  "
                f"Δdd={float(l['dd'] or 0) - float(g['dd'] or 0):+.1f}pt"
            )
        lines.append("")
    TXT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
