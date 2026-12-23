#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse DD-first: ls3f bull 少做多 + 峰值回撤熔断 — 2021→今.

Variants:
  base          bull=long (现网)
  bull_block    牛市停开
  bull_half     牛市半仓多
  bull_short    牛市改空
  peak_dd_30/40/50  权益相对峰值回撤≥N% → 全平+停开至回到线上方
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
OUT = FLOW / f"live_ls3f_dd_cut_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, bull_mode, peak_dd_frac)
VARIANTS = (
    ("base", "long", 0.0),
    ("bull_block", "block", 0.0),
    ("bull_half", "half", 0.0),
    ("bull_short", "short", 0.0),
    ("peak_dd_30", "long", 0.30),
    ("peak_dd_40", "long", 0.40),
    ("peak_dd_50", "long", 0.50),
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
    label, bull_mode, peak_frac = payload
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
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
        trend_bull_mode=str(bull_mode),
        board_displace_filter=False,
        loss_day_streak_cap=3,
        loss_day_streak_flat=True,
        peak_dd_frac=float(peak_frac),
        peak_dd_flat=True,
    )
    return {
        "window": "2021now",
        "label": label,
        "bull_mode": bull_mode,
        "peak_dd_frac": float(peak_frac),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_peak_dd": r.get("n_peak_dd"),
        "n_skip_peak_dd": r.get("n_skip_peak_dd"),
        "n_peak_dd_flat_legs": r.get("n_peak_dd_flat_legs"),
        "win_exit_pct": r.get("win_exit_pct"),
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

    specs = list(VARIANTS)
    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(16, cpu - 2)), len(specs)))
    print(
        f"parity: ls3f pack | DD-cut: bull_mode + peak_dd_flat | 2021→now | "
        f"aligned=[full universe, compound] approx=[coarse 1H]",
        flush=True,
    )
    print(
        f"jobs={len(specs)} workers={workers} eq0={EQ0} "
        f"labels={[v[0] for v in VARIANTS]}",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, s): s[0] for s in specs}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {lab}: {e}", flush=True)
                continue
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={float(row['pnl'] or 0):+.1f} "
                f"dd={row['dd']}% end={row['equity_end']} "
                f"longE={row.get('n_enter_long')} peakN={row.get('n_peak_dd')}",
                flush=True,
            )

    order = {m[0]: i for i, m in enumerate(VARIANTS)}
    rows.sort(key=lambda r: order.get(str(r.get("label")), 99))
    # rank by dd ascending then pnl desc for report
    ranked = sorted(
        rows,
        key=lambda r: (float(r.get("dd") or 99), -float(r.get("pnl") or 0)),
    )
    base = next((r for r in rows if r.get("label") == "base"), None)

    lines = [
        "=== ls3f 降DD：bull少做多 + 峰值回撤熔断（2021→今 粗测）===",
        "peak_dd_N = mtm≤peak×(1-N%) 全平并停开，回到线上方才恢复",
        "",
        "-- by label --",
    ]
    for r in rows:
        lines.append(
            f"  {r['label']:12s} pnl={float(r['pnl'] or 0):+12.1f} "
            f"dd={float(r['dd'] or 0):5.2f}% end={float(r['equity_end'] or 0):.2f} "
            f"longE={int(r.get('n_enter_long') or 0)} "
            f"peakN={int(r.get('n_peak_dd') or 0)} "
            f"win={float(r.get('win_exit_pct') or 0):.1f}%"
        )
    lines.append("")
    lines.append("-- rank by dd (then pnl) --")
    for r in ranked:
        lines.append(
            f"  {r['label']:12s} dd={float(r['dd'] or 0):5.2f}% "
            f"pnl={float(r['pnl'] or 0):+12.1f}"
        )
    if base:
        lines.append("")
        lines.append("== vs base ==")
        bp = float(base.get("pnl") or 0)
        bd = float(base.get("dd") or 0)
        for r in rows:
            if r.get("label") == "base":
                continue
            lines.append(
                f"  {r['label']:12s} Δpnl={float(r.get('pnl') or 0) - bp:+12.1f} "
                f"Δdd={float(r.get('dd') or 0) - bd:+5.2f}pt"
            )

    text = "\n".join(lines) + "\n"
    payload = {
        "eq0": EQ0,
        "window": "2021now",
        "goal": "cut DD",
        "parity": {
            "aligned": ["ls3f", "full universe", "compound"],
            "approx": ["coarse 1H", "peak_dd uses MTM vs running peak"],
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
