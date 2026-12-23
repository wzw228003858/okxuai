#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Same-inst re-entry after TP — live-parity 6-slot, SL-inst cool 1h fixed.

Modes (other coins still fill free slots):
  immediate — current live: TP then can re-open same inst same hour
  hour      — TP'd inst blocked until next BJ hour
  cool_1h   — TP'd inst blocked 1h from hit (same duration as live SL cool)
  share_sl  — alias of cool_1h while live SL cool = 1h (kept as labeled row)

Parity: deny/coolskip/funding OFF, TP3%/SL10%, anytime6, no window, eq*0.95/6,
intrabar dual-touch 30m→15m→5m→1m.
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

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_tp_reentry_sweep.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_tp_reentry_sweep.txt"

TP = 0.03
SL = 0.10
SL_COOL_H = 1.0  # live BOARD_SL_COOL_SEC=3600
DENY: set[str] = set()
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS

# (label, tp_reentry, tp_cool_h)
MODES = (
    ("immediate", "immediate", 0.0),
    ("hour", "hour", 0.0),
    ("cool_1h", "cool", 1.0),
)

_WORKER: dict = {}


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    _WORKER["maps"] = bt._maps(panel)
    _WORKER["stamps"] = ob._all_hour_stamps(_WORKER["maps"])
    _WORKER["intrabar"] = IntraBarResolver(pause=0.02, http_workers=4)


def _run_job(label: str, tp_reentry: str, tp_cool_h: float, t0: int, t1: int, kind: str):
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
        sl_cool_h=SL_COOL_H,
        tp_reentry=tp_reentry,
        tp_cool_h=tp_cool_h,
        intrabar=_WORKER["intrabar"],
    )
    return label, kind, r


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
    for label, mode, tph in MODES:
        jobs.append((label, mode, tph, cut1y, last + 1, "1y"))
        for t0 in starts:
            jobs.append((label, mode, tph, t0, t0 + YEAR, "r12"))

    parity = (
        "parity: anytime6 denyOFF coolskipOFF fundingOFF TP3%/SL10% SL-inst-cool=1h "
        "no_window open24 | TP-same-inst policy sweep | "
        "intrabar dual-touch 30m→15m→5m→1m | compound eq*0.95/6"
    )
    print(parity, flush=True)
    print(
        f"TP reentry sweep | jobs={len(jobs)} workers={n_workers} "
        f"insts={len(panel)} r12={len(starts)} seed={SEED}",
        flush=True,
    )
    hdr = (
        f"{'mode':>10} {'1y_pnl':>14} {'1y_dd':>7} {'ent':>6} {'tp':>5} {'sl':>5} "
        f"{'skipTP':>6} {'r12+':>6} {'r12_med':>12} {'r12_ddmed':>9}"
    )
    print(hdr, flush=True)
    lines = [
        "止盈后同一币再开规则扫描（其它币仍可填空仓）",
        "immediate=现网；hour=本小时不再开该币；cool_1h=止盈后1h冷却（与现网止损冷却同长）",
        parity,
        f"workers={n_workers} jobs={len(jobs)}",
        hdr,
        "",
    ]
    report = {"parity": parity, "sl_cool_h": SL_COOL_H, "seed": SEED, "levels": {}}

    buckets = {m[0]: {"1y": None, "r12": []} for m in MODES}
    done = 0
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_job, *job) for job in jobs]
        for fut in as_completed(futs):
            label, kind, r = fut.result()
            if kind == "1y":
                buckets[label]["1y"] = r
            else:
                buckets[label]["r12"].append(r)
            done += 1
            if done % 5 == 0 or done == len(jobs):
                print(f"  progress {done}/{len(jobs)}", flush=True)

    for label, _mode, _tph in MODES:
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
                "n_skip_tp_reentry": y.get("n_skip_tp_reentry", 0),
                "n_intrabar_fallback": y.get("n_intrabar_fallback", 0),
                "blew": y["blew"],
            },
            "random12": summ,
        }
        row = (
            f"{label:>10} {y['pnl']:+14.1f} {y['dd']:7.1f} {y['n_enter']:6d} "
            f"{y['n_tp']:5d} {y['n_sl']:5d} {y.get('n_skip_tp_reentry', 0):6d} "
            f"{summ['pos']:2d}/{summ['n']} {summ['med']:+12.1f} {summ['dd_med']:8.1f}%"
        )
        print(row, flush=True)
        lines.append(row)

    by_pos = sorted(
        report["levels"].items(),
        key=lambda kv: (kv[1]["random12"]["pos"], kv[1]["random12"]["med"]),
        reverse=True,
    )
    verdict = (
        f"random12 best (pos,med): {by_pos[0][0]} "
        f"pos={by_pos[0][1]['random12']['pos']}/12 med={by_pos[0][1]['random12']['med']}; "
        f"live now = immediate (TP后再开同一币)"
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
