#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12 × 1y windows: anytime 6-slot (NO 8-min entry window).

Clarifies: slots stay 6; sample 12 random start dates each running 365d.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "random12_1y_no_window.json"
REC = ROOT / "runs" / "recommend_random12_1y_no_window.json"
SEED = 20260818
N = 12
YEAR = 365 * bt.DAY_MS


def main() -> int:
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N, len(cand_d))))

    print(
        f"random {N}×1y | anytime 6-slot | NO 8min window "
        f"(每小时有空位即可开) | TP3% SL10% cool/deny | seed={SEED}",
        flush=True,
    )
    samples = []
    for i, t0 in enumerate(starts, 1):
        rr = a6.simulate_6slot(
            maps, stamps, deny, cool=True, t0=t0, t1=t0 + YEAR, max_slots=6
        )
        samples.append(rr)
        print(
            f"{i:2d} {rr.get('range','')}  pnl={rr['pnl']:+12.1f}  "
            f"ret={rr['ret_pct']:10.1f}%  dd={rr['dd']:6.1f}%  "
            f"ent={rr['n_enter']:4d} tp/sl={rr['n_tp']}/{rr['n_sl']}  blew={rr['blew']}",
            flush=True,
        )

    pnls = [s["pnl"] for s in samples]
    dds = [s["dd"] for s in samples]
    summ = {
        "n": len(samples),
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med_pnl": round(sorted(pnls)[len(pnls) // 2], 1),
        "mean_pnl": round(sum(pnls) / len(pnls), 1),
        "min_pnl": round(min(pnls), 1),
        "max_pnl": round(max(pnls), 1),
        "med_dd": round(sorted(dds)[len(dds) // 2], 1),
        "max_dd": round(max(dds), 1),
        "min_dd": round(min(dds), 1),
    }
    print("\nSUMMARY", summ, flush=True)

    report = {
        "meaning": "取消整点8分钟限制；仍6仓；随机12个不同起点各跑满一年",
        "rule": {
            "enter": "每1H 有空位且 Top3→gate 可开（无8分钟窗）",
            "slots": 6,
            "tp": 0.03,
            "sl": 0.1,
            "sizing": "eq*0.95/6",
        },
        "summary": summ,
        "samples": samples,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "name": "random12_1y_no_8min_window",
                "live": False,
                "not_12_slots": True,
                "summary": summ,
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
