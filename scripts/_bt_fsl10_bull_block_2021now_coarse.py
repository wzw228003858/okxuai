#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse A/B: F_sl10 melt17 vs BTC bull-block shorts — 2021→今.

bull_block: trend_dir + MA50/200 stack + bull_mode=block
  → bull idle; bear/range short-only (no long).
Baseline: same pack, no trend.

Parity: full universe, compound eq*0.95/8, melt17 不跨日, anytime8 TP3/SL10.
Approx: coarse 1H (no intrabar); no hist Top250 ticker.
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
OUT = FLOW / f"live_fsl10_bull_block_2021now_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# label, trend_dir, bull_mode, inst
VARIANTS = (
    ("baseline_melt17", False, "block", "BTC-USDT-SWAP"),
    ("bull_block_btc", True, "block", "BTC-USDT-SWAP"),
    ("bull_block_eth", True, "block", "ETH-USDT-SWAP"),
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


def _year_ends(daily: list) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in daily or []:
        d = str(row.get("day") or "")
        if len(d) >= 4 and row.get("mtm") is not None:
            out[d[:4]] = float(row["mtm"])
    return out


def _job(args: tuple) -> dict:
    label, tdir, bull_mode, inst = args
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
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        trend_dir=bool(tdir),
        trend_inst=str(inst),
        trend_bull_mode=str(bull_mode),
        board_displace_filter=False,
    )
    return {
        "label": label,
        "trend_dir": bool(tdir),
        "trend_inst": inst if tdir else "",
        "bull_mode": bull_mode if tdir else "",
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_skip_trend": r.get("n_skip_trend"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_hours_by_regime": r.get("n_hours_by_regime"),
        "year_end_mtm": _year_ends(r.get("daily") or []),
        "range": r.get("range"),
        "blew": r.get("blew"),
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
        "parity: F_sl10 melt17 anytime8 TP3/SL10 | bull_block=BTC/ETH MA stack idle in bull | "
        "aligned=[full universe, compound] approx=[coarse 1H; no hist Top250]",
        flush=True,
    )
    print(f"jobs={len(specs)} workers={workers} eq0={EQ0} window=2021→now", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, a): a[0] for a in specs}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                row = {"label": lab, "error": str(e), "pnl": None, "dd": None}
            rows.append(row)
            print(
                f"  {row.get('label')}: pnl={row.get('pnl')} dd={row.get('dd')} "
                f"enter={row.get('n_enter')} long={row.get('n_enter_long')} "
                f"reg={row.get('n_hours_by_regime')}",
                flush=True,
            )

    rows.sort(key=lambda r: str(r.get("label") or ""))
    base = next((r for r in rows if r.get("label") == "baseline_melt17"), None)
    payload = {
        "eq0": EQ0,
        "window": "2021now",
        "rows": rows,
        "parity": {
            "aligned": ["full universe", "compound eq*0.95/8", "melt17 F_sl10"],
            "approx": ["coarse 1H", "no hist Top250"],
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== F_sl10 bull-block shorts COARSE 2021→今 ===",
        f"eq0={EQ0} compound | baseline vs BTC/ETH MA stack bull→stop shorts",
        "",
    ]
    b_pnl = float((base or {}).get("pnl") or 0)
    b_dd = float((base or {}).get("dd") or 0)
    for r in rows:
        if r.get("error"):
            lines.append(f"  {r.get('label')}: ERROR {r.get('error')}")
            continue
        pnl = float(r.get("pnl") or 0)
        dd = float(r.get("dd") or 0)
        tag = " ←对照" if r.get("label") == "baseline_melt17" else ""
        lines.append(
            f"  {r.get('label'):18s} pnl={pnl:+12.1f} dd={dd:6.2f}% "
            f"end={r.get('equity_end')} enter={r.get('n_enter')} "
            f"long={r.get('n_enter_long')} win={r.get('win_exit_pct')}%"
            f"{tag}"
        )
        if r.get("label") != "baseline_melt17" and base:
            lines.append(
                f"    vs baseline: Δpnl={pnl - b_pnl:+.1f} Δdd={dd - b_dd:+.2f}pt "
                f"regime={r.get('n_hours_by_regime')}"
            )
        ye = r.get("year_end_mtm") or {}
        if ye:
            lines.append(f"    year_end_mtm={ye}")
    lines.append("")
    lines.append("Note: coarse only — not deploy proof vs intrabar. Live needs rebuild past 0.5.56.")
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
