#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12×1y with current live-parity engine (v0.5.45).

coolskip OFF, deny OFF, SL-inst cool 1h, TP refill t_hit+30s,
30s poll, MTM sizing, funding+hedge accounting, compound eq*0.95/6.
"""
from __future__ import annotations

import json
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_r12_neweng.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_r12_neweng.txt"
BJ = timezone(timedelta(hours=8))
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
DENY: set[str] = set()

_WORKER: dict = {}


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    _WORKER["maps"] = bt._maps(panel)
    _WORKER["stamps"] = ob._all_hour_stamps(_WORKER["maps"])
    _WORKER["intrabar"] = IntraBarResolver(pause=0.02, http_workers=4)


def _slim(r: dict) -> dict:
    r = dict(r)
    r.pop("inst_stats", None)
    return {
        "pnl": r.get("pnl"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_poll_fill": r.get("n_poll_fill"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "fund_pnl": r.get("fund_pnl"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "win_exit_pct": r.get("win_exit_pct"),
    }


def _run_one(t0: int, t1: int, kind: str) -> tuple[int, str, dict]:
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
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
    )
    return t0, kind, _slim(r)


def _workers() -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2))


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    cut1y = t_max - YEAR
    jobs = [(cut1y, t_max + 1, "1y")] + [(t0, t0 + YEAR, "r12") for t0 in starts]
    n_workers = min(_workers(), len(jobs))
    parity = (
        f"parity: anytime6 denyOFF coolskipOFF TP3/SL10 SL-cool1h "
        f"poll30s MTM eq*0.95/6 funding+hedge<=-0.1pct "
        f"intrabar 30m-1s no_window | seed={SEED}"
    )
    print(parity, flush=True)
    print(
        f"neweng r12+last1y | jobs={len(jobs)} workers={n_workers} "
        f"insts={len(panel)} hours={len(stamps)}",
        flush=True,
    )
    hdr = (
        f"{'#':>2} {'start':>10} {'pnl':>14} {'dd':>7} {'ent':>6} "
        f"{'tp':>5} {'sl':>5} {'fund':>10} blew"
    )
    print(hdr, flush=True)
    last1y = None
    rows: dict[int, dict] = {}
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_one, *j) for j in jobs]
        done = 0
        for fut in as_completed(futs):
            t0, kind, r = fut.result()
            if kind == "1y":
                last1y = r
            else:
                rows[t0] = r
            done += 1
            print(
                f"  progress {done}/{len(jobs)} {kind} {r.get('range')} pnl={r.get('pnl')}",
                flush=True,
            )

    lines = [
        "现网对齐新引擎 · 随机12×1年 + 最近1年 · 复利 eq*0.95/6 种子500",
        parity,
        f"workers={n_workers}",
        hdr,
        "",
    ]
    if last1y:
        yline = (
            f"  last1y {last1y.get('range')} pnl={last1y['pnl']:+.1f} "
            f"dd={last1y['dd']:.1f} ent={last1y['n_enter']} "
            f"tp={last1y['n_tp']} sl={last1y['n_sl']} blew={last1y.get('blew')}"
        )
        print(yline, flush=True)
        lines.append(yline)
        lines.append("")
    samples = []
    for i, t0 in enumerate(starts, 1):
        r = rows[t0]
        samples.append(r)
        start = datetime.fromtimestamp(t0 / 1000.0, tz=BJ).strftime("%Y-%m-%d")
        line = (
            f"{i:2d} {start:>10} {r['pnl']:+14.1f} {r['dd']:7.1f} {r['n_enter']:6d} "
            f"{r['n_tp']:5d} {r['n_sl']:5d} {float(r.get('fund_pnl') or 0):+10.1f} "
            f"{r.get('blew')}"
        )
        print(line, flush=True)
        lines.append(line)

    pnls = [s["pnl"] for s in samples]
    dds = [s["dd"] for s in samples]
    summ = {
        "n": len(samples),
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med": round(sorted(pnls)[len(pnls) // 2], 1),
        "mean": round(sum(pnls) / len(pnls), 1),
        "min": round(min(pnls), 1),
        "max": round(max(pnls), 1),
        "dd_max": round(max(dds), 1),
        "dd_med": round(sorted(dds)[len(dds) // 2], 1),
    }
    verdict = (
        f"r12 {summ['pos']}/{summ['n']} 中位pnl={summ['med']:+.1f} "
        f"dd中位={summ['dd_med']}% dd最大={summ['dd_max']}% blew={summ['blew']}"
    )
    if last1y:
        verdict += f" | last1y pnl={last1y['pnl']:+.1f} dd={last1y['dd']:.1f}"
    print(verdict, flush=True)
    lines.extend(["", verdict])
    report = {
        "parity": parity,
        "seed": SEED,
        "workers": n_workers,
        "sizing": "compound eq*0.95/6 seed 500",
        "last_1y": last1y,
        "windows": [
            {"t0": t0, **rows[t0]}
            for t0 in starts
        ],
        "random12": summ,
        "verdict": verdict,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
