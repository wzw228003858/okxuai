#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep per-inst SL cooldown hours — live parity + intrabar dual-touch resolve.

Parity (recommend_F_sl10 / live v0.5.44):
  anytime 6-slot, deny OFF, coolskip OFF, funding OFF (BT has no funding hist),
  TP3%/SL10%, no hour-window (hourly board), compound eq*0.95/6,
  board open24 wide ≈ ticker last/open24h Top250.

Intrabar: when 1H can hit BOTH TP and SL → cascade 30m→15m→5m→1m (disk+API).
Fallback only if finer bars missing: SL-before-TP (counted).

Workers default min(6, cpu-2) — API-bound when drilling.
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

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_sl_inst_cool_sweep.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_sl_inst_cool_sweep.txt"

TP = 0.03
SL = 0.10
DENY: set[str] = set()
COOL_H = (0, 1, 2, 3, 4, 6, 8, 12, 24)
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS

_WORKER: dict = {}


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    _WORKER["maps"] = bt._maps(panel)
    _WORKER["stamps"] = ob._all_hour_stamps(_WORKER["maps"])
    _WORKER["intrabar"] = IntraBarResolver(pause=0.02, http_workers=4)


def _run_job(cool_h: float, t0: int, t1: int, kind: str) -> tuple:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        DENY,
        cool=False,
        t0=t0,
        t1=t1,
        tp=TP,
        sl=SL,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=cool_h,
        intrabar=_WORKER["intrabar"],
    )
    ib = _WORKER["intrabar"]
    r["intrabar_stats"] = {
        "resolve": ib.n_resolve,
        "fallback": ib.n_fallback,
        "fetch": ib.n_fetch,
        "disk": ib.n_disk,
        "fail": ib.n_fail,
        "by_bar": dict(ib.n_by_bar),
    }
    return cool_h, kind, t0, r


def _label(cool_h: float) -> str:
    return f"{int(cool_h)}h" if float(cool_h) == int(cool_h) else f"{cool_h}h"


def _workers() -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    # API-bound when drilling — keep headroom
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

    jobs: list[tuple[float, int, int, str]] = []
    for cool_h in COOL_H:
        jobs.append((float(cool_h), cut1y, last + 1, "1y"))
        for t0 in starts:
            jobs.append((float(cool_h), t0, t0 + YEAR, "r12"))

    parity = (
        "parity: anytime6 denyOFF coolskipOFF fundingOFF(no hist) TP3%/SL10% "
        "no_window hourly open24 wide≈ticker Top250 | "
        "intrabar dual-touch 30m→15m→5m→1m | compound eq*0.95/6"
    )
    print(parity, flush=True)
    print(
        f"6slot SL-inst-cool sweep | jobs={len(jobs)} workers={n_workers} "
        f"insts={len(panel)} hours={len(stamps)} r12={len(starts)} seed={SEED}",
        flush=True,
    )

    hdr = (
        f"{'cool_h':>6} {'1y_pnl':>14} {'1y_dd':>7} {'ent':>6} {'skip':>6} "
        f"{'drill':>6} {'fb':>4} "
        f"{'r12+':>6} {'r12_med':>12} {'r12_ddmax':>9} {'r12_ddmed':>9}"
    )
    print(hdr, flush=True)
    lines = [
        "全天6仓 · 现网对齐 · 单币种止损冷却扫描",
        parity,
        f"workers={n_workers} jobs={len(jobs)}",
        hdr,
        "",
    ]
    report = {
        "parity": parity,
        "tp": TP,
        "sl": SL,
        "deny": False,
        "coolskip": False,
        "funding": False,
        "intrabar": "30m→15m→5m→1m on dual-touch; else 1H",
        "seed": SEED,
        "workers": n_workers,
        "levels": {},
    }

    buckets: dict[float, dict] = {
        float(h): {"1y": None, "r12": []} for h in COOL_H
    }
    done = 0
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_job, *job) for job in jobs]
        for fut in as_completed(futs):
            cool_h, kind, _t0, r = fut.result()
            if kind == "1y":
                buckets[cool_h]["1y"] = r
            else:
                buckets[cool_h]["r12"].append(r)
            done += 1
            if done % 5 == 0 or done == len(jobs):
                print(f"  progress {done}/{len(jobs)}", flush=True)

    for cool_h in COOL_H:
        label = _label(cool_h)
        y = buckets[float(cool_h)]["1y"]
        samples = buckets[float(cool_h)]["r12"]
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
        report["levels"][label] = {
            "last_1y": {
                "pnl": y["pnl"],
                "dd": y["dd"],
                "n_enter": y["n_enter"],
                "n_tp": y["n_tp"],
                "n_sl": y["n_sl"],
                "n_skip_sl_cool": y.get("n_skip_sl_cool", 0),
                "n_intrabar": y.get("n_intrabar", 0),
                "n_intrabar_fallback": y.get("n_intrabar_fallback", 0),
                "blew": y["blew"],
                "intrabar_stats": y.get("intrabar_stats"),
            },
            "random12": summ,
        }
        row = (
            f"{label:>6} {y['pnl']:+14.1f} {y['dd']:7.1f} {y['n_enter']:6d} "
            f"{y.get('n_skip_sl_cool', 0):6d} "
            f"{y.get('n_intrabar', 0):6d} {y.get('n_intrabar_fallback', 0):4d} "
            f"{summ['pos']:2d}/{summ['n']} {summ['med']:+12.1f} "
            f"{summ['dd_max']:8.1f}% {summ['dd_med']:8.1f}%"
        )
        print(row, flush=True)
        lines.append(row)

    by_pos = sorted(
        report["levels"].items(),
        key=lambda kv: (kv[1]["random12"]["pos"], kv[1]["random12"]["med"]),
        reverse=True,
    )
    by_1y = max(report["levels"].items(), key=lambda kv: kv[1]["last_1y"]["pnl"])
    by_dd = min(report["levels"].items(), key=lambda kv: kv[1]["random12"]["dd_med"])
    verdict = (
        f"random12 best (pos,med): {by_pos[0][0]} "
        f"pos={by_pos[0][1]['random12']['pos']}/12 med={by_pos[0][1]['random12']['med']}; "
        f"best r12_dd_med: {by_dd[0]} dd_med={by_dd[1]['random12']['dd_med']}%; "
        f"last1y peak: {by_1y[0]} pnl={by_1y[1]['last_1y']['pnl']}; "
        f"live default cool=1h"
    )
    print(verdict, flush=True)
    lines.append("")
    lines.append(verdict)
    report["verdict"] = verdict

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
