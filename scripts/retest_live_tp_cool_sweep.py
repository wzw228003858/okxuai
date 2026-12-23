#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TP same-inst cooldown vs immediate refill — new engine, r12 + last 1y.

immediate = live: wait 30s then same coin can re-enter.
Nh = block that inst for N hours after TP (other coins still fill).
"""
from __future__ import annotations

import json
import os
import random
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

OUT = ROOT / "runs" / "bt_flows" / "live_tp_cool_sweep.json"
TXT = ROOT / "runs" / "bt_flows" / "live_tp_cool_sweep.txt"
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
DENY: set[str] = set()
# (label, tp_reentry, tp_cool_h)
MODES = (
    ("immediate", "immediate", 0.0),
    ("1h", "cool", 1.0),
    ("2h", "cool", 2.0),
    ("4h", "cool", 4.0),
    ("8h", "cool", 8.0),
)

_WORKER: dict = {}


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    _WORKER["maps"] = bt._maps(panel)
    _WORKER["stamps"] = ob._all_hour_stamps(_WORKER["maps"])
    _WORKER["intrabar"] = IntraBarResolver(pause=0.02, http_workers=4)


def _slim(r: dict) -> dict:
    return {
        "pnl": r.get("pnl"),
        "dd": r.get("dd"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_skip_tp_reentry": r.get("n_skip_tp_reentry"),
        "fund_pnl": r.get("fund_pnl"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _run_job(label: str, mode: str, tp_h: float, t0: int, t1: int, kind: str):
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
        tp_reentry=mode,
        tp_cool_h=float(tp_h),
        entry_window_sec=0,
        intrabar=_WORKER["intrabar"],
    )
    return label, kind, _slim(r)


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
    n_workers = _workers()
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    cut1y = last - YEAR

    jobs = []
    for label, mode, tp_h in MODES:
        jobs.append((label, mode, tp_h, cut1y, last + 1, "1y"))
        for t0 in starts:
            jobs.append((label, mode, tp_h, t0, t0 + YEAR, "r12"))

    parity = (
        f"parity: anytime6 denyOFF coolskipOFF TP3/SL10 SL-cool1h poll30s "
        f"MTM eq*0.95/6 funding+hedge | TP same-inst cool vs immediate seed={SEED}"
    )
    print(parity, flush=True)
    print(f"TP cool sweep | jobs={len(jobs)} workers={n_workers}", flush=True)
    hdr = (
        f"{'mode':>10} {'1y_pnl':>14} {'1y_dd':>7} {'ent':>6} "
        f"{'r12+':>6} {'r12_med':>12} {'r12_ddmed':>9}"
    )
    print(hdr, flush=True)

    buckets = {m[0]: {"1y": None, "r12": []} for m in MODES}
    done = 0
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_job, *j) for j in jobs]
        for fut in as_completed(futs):
            label, kind, r = fut.result()
            if kind == "1y":
                buckets[label]["1y"] = r
            else:
                buckets[label]["r12"].append(r)
            done += 1
            if done % 3 == 0 or done == len(jobs):
                print(f"  progress {done}/{len(jobs)}", flush=True)

    lines = [
        "止盈后同币冷却 vs 立即再开 · 新引擎 · r12+最近1年 · 复利",
        "immediate=现网（止盈后再等30s可开同币）；Nh=该币止盈后N小时不开",
        parity,
        hdr,
        "",
    ]
    report = {"parity": parity, "seed": SEED, "modes": {}}
    for label, _mode, _h in MODES:
        y = buckets[label]["1y"]
        samples = buckets[label]["r12"]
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
        report["modes"][label] = {"last_1y": y, "random12": summ}
        row = (
            f"{label:>10} {y['pnl']:+14.1f} {y['dd']:7.1f} {y['n_enter']:6d} "
            f"{summ['pos']:2d}/{summ['n']} {summ['med']:+12.1f} {summ['dd_med']:8.1f}%"
        )
        print(row, flush=True)
        lines.append(row)

    by_pos = sorted(
        report["modes"].items(),
        key=lambda kv: (kv[1]["random12"]["pos"], kv[1]["random12"]["med"]),
        reverse=True,
    )
    verdict = (
        f"random12 best (pos,med): {by_pos[0][0]} "
        f"pos={by_pos[0][1]['random12']['pos']}/12 med={by_pos[0][1]['random12']['med']}; "
        f"live now=immediate"
    )
    print(verdict, flush=True)
    lines.extend(["", verdict])
    report["verdict"] = verdict
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
