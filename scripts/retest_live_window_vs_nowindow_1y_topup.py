#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: hour-open 8min window vs no-window, day-end topup to 500."""
from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_window_vs_nowindow_last1y_topup500.json"
TXT = ROOT / "runs" / "bt_flows" / "live_window_vs_nowindow_last1y_topup500.txt"
DENY: set[str] = set()
TOPUP = 500.0
MODES = (("with_window_8m", 480), ("no_window", 0))

_WORKER: dict = {}


def _trim_maps(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init_worker(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    maps = _trim_maps(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, http_workers=1
    )


def _run(label: str, win_sec: int, t0: int, t1: int) -> dict:
    daily = ROOT / "runs" / "bt_flows" / f"live_{label}_last1y_topup500_daily.csv"
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        DENY,
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=int(win_sec),
        daily_path=daily,
        intrabar=_WORKER["intrabar"],
        topup_floor=TOPUP,
    )
    return {
        "mode": label,
        "entry_window_sec": win_sec,
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_poll_fill": r.get("n_poll_fill"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_topup": r.get("n_topup"),
        "topup_sum": r.get("topup_sum"),
        "capital_in": r.get("capital_in"),
        "fund_pnl": r.get("fund_pnl"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "daily_path": str(daily),
    }


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    keep = last - 370 * bt.DAY_MS
    cut = last - 365 * bt.DAY_MS
    t1 = last + 1
    print(
        "last1y window8m vs nowindow | topup500 | 6slot TP3/SL10 SLcool1h "
        "1m wick compound | jobs=2 workers=2",
        flush=True,
    )
    del panel, maps, stamps
    rows: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=2,
        initializer=_init_worker,
        initargs=(keep, last),
        max_tasks_per_child=1,
    ) as ex:
        futs = {
            ex.submit(_run, lab, win, cut, t1): lab for lab, win in MODES
        }
        for fut in as_completed(futs):
            row = fut.result()
            rows[row["mode"]] = row
            print(
                f"  done {row['mode']} pnl={row['pnl']:+.1f} end={row['equity_end']:.1f} "
                f"topup={row['topup_sum']:.1f} dd={row['dd']} ent={row['n_enter']}",
                flush=True,
            )
    ordered = [rows[lab] for lab, _ in MODES]
    lines = [
        "近1年 整点后8分钟开仓 vs 无窗 · 日终补到500 · 6仓 复利",
        "",
    ]
    for row in ordered:
        line = (
            f"{row['mode']:18s} pnl={row['pnl']:+12.1f} end={row['equity_end']:12.1f} "
            f"topup={row['topup_sum']:8.1f} n_topup={row['n_topup']:3d} "
            f"dd={row['dd']:6.1f} min_eq={row['min_eq']:8.1f} "
            f"ent={row['n_enter']:5d} tp/sl={row['n_tp']}/{row['n_sl']}"
        )
        print(line, flush=True)
        lines.append(line)
    w, n = rows["with_window_8m"], rows["no_window"]
    verdict = (
        f"1y trading-pnl window8m={w['pnl']:+.1f} vs nowindow={n['pnl']:+.1f} | "
        f"topup {w['topup_sum']:.1f} vs {n['topup_sum']:.1f} | "
        f"ent {w['n_enter']} vs {n['n_enter']}"
    )
    print(verdict, flush=True)
    lines.extend(["", verdict])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "parity": "last1y 6slot 1m wick compound + day-end topup-to-500",
                "topup_floor": TOPUP,
                "modes": ordered,
                "verdict": verdict,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
