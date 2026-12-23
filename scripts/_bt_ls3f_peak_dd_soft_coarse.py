#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse: ls3f 松版峰值回撤 — 降DD但收益别掉太多.

2021→今. peak_dd: mtm≤peak*(1-frac) 时停开；flat=全平 / block=只停开.
现网 maxDD≈81%，故扫 55%~75% 松阈值（30%~50% 已证实收益崩）。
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
OUT = FLOW / f"live_ls3f_peak_dd_soft_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, peak_dd_frac, peak_dd_flat)
VARIANTS = (
    ("base", 0.0, True),
    ("peak55_flat", 0.55, True),
    ("peak60_flat", 0.60, True),
    ("peak65_flat", 0.65, True),
    ("peak70_flat", 0.70, True),
    ("peak75_flat", 0.75, True),
    ("peak60_block", 0.60, False),
    ("peak70_block", 0.70, False),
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
    label, peak_frac, do_flat = payload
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
        board_displace_filter=False,
        loss_day_streak_cap=3,
        loss_day_streak_flat=True,
        peak_dd_frac=float(peak_frac),
        peak_dd_flat=bool(do_flat),
    )
    return {
        "window": "2021now",
        "label": label,
        "peak_dd_frac": float(peak_frac),
        "peak_dd_flat": bool(do_flat) if float(peak_frac) > 0 else False,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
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
        f"parity: ls3f | soft peak_dd (keep PnL) | 2021→now | "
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
                f"peakN={row.get('n_peak_dd')}",
                flush=True,
            )

    order = {m[0]: i for i, m in enumerate(VARIANTS)}
    rows.sort(key=lambda r: order.get(str(r.get("label")), 99))
    base = next((r for r in rows if r.get("label") == "base"), None)
    bp = float((base or {}).get("pnl") or 0)
    bd = float((base or {}).get("dd") or 0)

    # Prefer: DD down, PnL keep ≥70% of base
    keep = []
    for r in rows:
        if r.get("label") == "base":
            continue
        pnl = float(r.get("pnl") or 0)
        dd = float(r.get("dd") or 0)
        if bp > 0 and pnl >= 0.7 * bp and dd < bd - 0.5:
            keep.append(r)

    lines = [
        "=== ls3f 松版峰值回撤（2021→今 粗测）目标: DD↓ 且收益别掉太多 ===",
        "flat=触及线全平+停开; block=只停开、持仓继续",
        "",
    ]
    for r in rows:
        pnl = float(r.get("pnl") or 0)
        dd = float(r.get("dd") or 0)
        tag = ""
        if r.get("label") != "base" and bp > 0:
            if pnl >= 0.7 * bp and dd < bd - 0.5:
                tag = " <<OK"
            elif pnl < 0.5 * bp:
                tag = " <<PnL_too_low"
        lines.append(
            f"  {r['label']:14s} pnl={pnl:+12.1f} dd={dd:5.2f}% "
            f"end={float(r.get('equity_end') or 0):.2f} "
            f"peakN={int(r.get('n_peak_dd') or 0)} "
            f"flatLegs={int(r.get('n_peak_dd_flat_legs') or 0)}{tag}"
        )
    if base:
        lines.append("")
        lines.append("== vs base ==")
        for r in rows:
            if r.get("label") == "base":
                continue
            lines.append(
                f"  {r['label']:14s} Δpnl={float(r.get('pnl') or 0) - bp:+12.1f} "
                f"({(float(r.get('pnl') or 0) / bp * 100 if bp else 0):.0f}% of base) "
                f"Δdd={float(r.get('dd') or 0) - bd:+5.2f}pt"
            )
    lines.append("")
    if keep:
        lines.append(
            "candidates (PnL≥70% base & DD↓≥0.5pt): "
            + ", ".join(str(r["label"]) for r in keep)
        )
    else:
        lines.append("candidates: 无（没有又保≥70%收益又明显降DD的）")

    text = "\n".join(lines) + "\n"
    payload = {
        "eq0": EQ0,
        "window": "2021now",
        "goal": "cut DD without losing too much PnL",
        "pnl_keep_floor": 0.7,
        "candidates": [r["label"] for r in keep],
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
