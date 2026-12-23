#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: empty deny vs H1-loser deny (55). Same engine as topup500 6slot."""
from __future__ import annotations

import json
import os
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

OUT = ROOT / "runs" / "bt_flows" / "live_deny_new_vs_empty_last1y.json"
TXT = ROOT / "runs" / "bt_flows" / "live_deny_new_vs_empty_last1y.txt"
NEW_PATH = ROOT / "runs" / "bt_flows" / "deny_h1_losers.json"
TOPUP = 500.0

_WORKER: dict = {}


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    maps = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, http_workers=1
    )


def _slim(r: dict) -> dict:
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_topup": r.get("n_topup"),
        "topup_sum": r.get("topup_sum"),
        "win_exit_pct": r.get("win_exit_pct"),
        "range": r.get("range"),
        "blew": r.get("blew"),
    }


def _run(label: str, deny: list[str], t0: int, t1: int) -> dict:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        set(deny),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
        topup_floor=TOPUP,
    )
    out = _slim(r)
    out["label"] = label
    out["n_deny"] = len(deny)
    return out


def main() -> int:
    new = json.loads(NEW_PATH.read_text(encoding="utf-8")).get("instruments") or []
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    keep = last - 370 * bt.DAY_MS
    cut = last - 365 * bt.DAY_MS
    t1 = last + 1
    print(
        f"last1y empty vs new-loser-deny | n_new={len(new)} | "
        f"6slot topup500 | jobs=2 workers=2",
        flush=True,
    )
    del panel, maps, stamps
    jobs = [("empty", []), ("new_losers", list(new))]
    rows: dict[str, dict] = {}
    n_w = min(2, int(os.cpu_count() or 2) - 0)
    n_w = max(1, min(2, n_w))
    with ProcessPoolExecutor(
        max_workers=n_w,
        initializer=_init,
        initargs=(keep, last),
        max_tasks_per_child=1,
    ) as ex:
        futs = {ex.submit(_run, lab, deny, cut, t1): lab for lab, deny in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows[row["label"]] = row
            print(
                f"  done {row['label']} pnl={row['pnl']:+.1f} end={row['equity_end']:.1f} "
                f"ent={row['n_enter']} topup={row['topup_sum']:.1f} deny={row['n_deny']}",
                flush=True,
            )
    empty, neu = rows["empty"], rows["new_losers"]
    lines = [
        "近1年 空名单 vs 前半年亏损币新名单（前半年对全年有样本内）",
        f"empty      pnl={empty['pnl']:+.1f} end={empty['equity_end']:.1f} ent={empty['n_enter']} topup={empty['topup_sum']:.1f}",
        f"new_losers pnl={neu['pnl']:+.1f} end={neu['equity_end']:.1f} ent={neu['n_enter']} topup={neu['topup_sum']:.1f} n_deny={neu['n_deny']}",
        f"new - empty: {float(neu['pnl']) - float(empty['pnl']):+.1f}",
    ]
    text = "\n".join(lines)
    print(text, flush=True)
    OUT.write_text(
        json.dumps(
            {
                "parity": "last1y 6slot topup500 empty vs H1-loser deny; H1 in-sample for new list",
                "rows": [empty, neu],
                "delta_pnl": float(neu["pnl"]) - float(empty["pnl"]),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    TXT.write_text(text + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
