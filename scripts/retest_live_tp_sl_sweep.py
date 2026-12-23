#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TP/SL grid on live-expectancy engine.

1m is only cached for ~last 90d board names — not r12×1y.
Uses three non-overlapping 30d slices in that window.
Compound eq*0.95/6, seed 500. Coolskip/deny OFF, SL-inst cool 1h, no window.
"""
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

OUT = ROOT / "runs" / "bt_flows" / "live_tp_sl_sweep.json"
TXT = ROOT / "runs" / "bt_flows" / "live_tp_sl_sweep.txt"
DENY: set[str] = set()
TPS = (0.015, 0.02, 0.025, 0.03, 0.04, 0.05)
SLS = (0.06, 0.08, 0.10, 0.12, 0.15, 0.20)

_WORKER: dict = {}


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps = ob._all_hour_stamps(maps)
    keep = int(stamps[-1]) - 95 * bt.DAY_MS if stamps else 0
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = IntraBarResolver(
        offline=False, keep_from_ms=keep, http_workers=1
    )


def _slim(r: dict) -> dict:
    return {
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "n_tp_miss": r.get("n_tp_miss"),
        "n_skip_vol": r.get("n_skip_vol"),
    }


def _run(tp: float, sl: float, t0: int, t1: int, wid: int) -> tuple:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        DENY,
        cool=False,
        t0=t0,
        t1=t1,
        tp=float(tp),
        sl=float(sl),
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
    )
    return tp, sl, wid, _slim(r)


def _workers() -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    return max(1, min(2, cpu - 2))


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    windows = [
        (last - 90 * bt.DAY_MS, last - 60 * bt.DAY_MS),
        (last - 60 * bt.DAY_MS, last - 30 * bt.DAY_MS),
        (last - 30 * bt.DAY_MS, last + 1),
    ]
    jobs = [(tp, sl, t0, t1, i) for tp in TPS for sl in SLS for i, (t0, t1) in enumerate(windows)]
    # One process: 8 workers each held a full 1m book and filled RAM.
    keep = int(last) - 95 * bt.DAY_MS
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = IntraBarResolver(
        offline=False, keep_from_ms=keep, http_workers=1
    )
    del panel
    print(
        f"tp/sl sweep | jobs={len(jobs)} workers=1 "
        f"tps={list(TPS)} sls={list(SLS)} windows=3x30d last90d 1m "
        f"(single process, 1m trimmed 95d)",
        flush=True,
    )
    cells: dict[tuple[float, float], dict[int, dict]] = {}
    done = 0
    for j in jobs:
        tp, sl, wid, r = _run(*j)
        cells.setdefault((tp, sl), {})[wid] = r
        done += 1
        if done == 1 or done % 5 == 0 or done == len(jobs):
            print(f"  progress {done}/{len(jobs)} tp={tp} sl={sl} pnl={r.get('pnl')}", flush=True)

    rows = []
    for tp in TPS:
        for sl in SLS:
            ws = [cells[(tp, sl)][i] for i in range(3)]
            pnls = [float(w["pnl"] or 0) for w in ws]
            rets = [float(w.get("ret_pct") or 0) for w in ws]
            dds = [float(w["dd"] or 0) for w in ws]
            pos = sum(1 for p in pnls if p > 0)
            blew = sum(1 for w in ws if w.get("blew"))
            med_pnl = sorted(pnls)[1]
            med_ret = sorted(rets)[1]
            med_dd = sorted(dds)[1]
            rows.append(
                {
                    "tp": tp,
                    "sl": sl,
                    "rr": round(tp / sl, 3) if sl else 0,
                    "pos": pos,
                    "blew": blew,
                    "med_pnl": round(med_pnl, 1),
                    "med_ret": round(med_ret, 2),
                    "mean_ret": round(sum(rets) / 3, 2),
                    "med_dd": round(med_dd, 2),
                    "worst_ret": round(min(rets), 2),
                    "windows": ws,
                }
            )
    rows.sort(key=lambda x: (-x["pos"], -x["med_ret"], x["med_dd"]))
    lines = [
        "TP/SL grid · 近90天三段×30天 · 复利 eq*0.95/6 种子500",
        "引擎: 止盈收盘穿过 / 止损最高价 / 滑点 / 成交额上限 / 止盈后本小时不回补",
        "无全年1m，不能跑 r12×1y；此网格只能当近况，不是长期期望",
        f"{'tp':>6} {'sl':>6} {'rr':>5} {'win':>5} {'medRet':>9} {'meanRet':>9} {'worst':>9} {'medDD':>7} blew",
    ]
    print(lines[-1], flush=True)
    for x in rows:
        line = (
            f"{x['tp']*100:5.1f}% {x['sl']*100:5.1f}% {x['rr']:5.2f} "
            f"{x['pos']}/3 {x['med_ret']:+8.1f}% {x['mean_ret']:+8.1f}% "
            f"{x['worst_ret']:+8.1f}% {x['med_dd']:6.1f}% {x['blew']}"
        )
        print(line, flush=True)
        lines.append(line)
    pick = rows[0]
    verdict = (
        f"pick tp={pick['tp']*100:.1f}% sl={pick['sl']*100:.1f}% "
        f"pos={pick['pos']}/3 medRet={pick['med_ret']:+.1f}% medDD={pick['med_dd']:.1f}%"
    )
    print(verdict, flush=True)
    lines.extend(["", verdict])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {"windows": "3x30d in last90d", "verdict": verdict, "rows": rows},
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
