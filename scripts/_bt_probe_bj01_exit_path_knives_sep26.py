# -*- coding: utf-8 -*-
"""Sep26 exit-path knives on mild_thin+c1h1. Paper path diag → BT probe.

Knives (vs base mt_c1h1, recommend unchanged):
  mm03_h30  — mae_dom_ratio=0.3, min_hold=30m
  noarm90   — dead_leg_min=90, peak_cap=0.03 (≈ never armed trail + red)
  dead60c1  — dead_leg_min=60, peak_cap=0.01 (known weak historically; foil)
  mm05_h60  — mae_dom 0.5 / 60m (milder)

workers=min(jobs,6). Do NOT change recommend/ledger.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_exit_path_knives_sep26.json"
MAX_WORKERS = 6
BASE_EQ_REF = 592.2  # mild_thin+c1h1 Sep ledger anchor

KNIVES = [
    ("base", {}),
    (
        "mm03_h30",
        {"mae_dom_ratio": 0.3, "mae_dom_min_hold_min": 30.0},
    ),
    (
        "noarm90",
        {"dead_leg_min": 90.0, "dead_leg_peak_cap": 0.03},
    ),
    (
        "dead60c1",
        {"dead_leg_min": 60.0, "dead_leg_peak_cap": 0.01},
    ),
    (
        "mm05_h60",
        {"mae_dom_ratio": 0.5, "mae_dom_min_hold_min": 60.0},
    ),
]


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": True,
            "mae_dom_ratio": 0.0,
            "mae_dom_min_hold_min": 60.0,
            "dead_leg_min": 0.0,
            "dead_leg_peak_cap": 0.0,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    ov.update(extra)
    return ov


def _last_eq(tag: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, tag
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
    }


def main() -> None:
    jobs = []
    for name, extra in KNIVES:
        tag = f"A_bj01_x_{name}"
        jobs.append((tag, "A", LAB, _ov(extra), "1m"))
        for p in (
            FLOW / f"F_overnight_{tag}_{LAB}_daily.csv",
            FLOW / f"F_trades_{tag}_{LAB}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win(LAB)[1])
    last_ms = ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} lab={LAB}", flush=True)
    results = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, _l, ov, _p = futs[fut]
            try:
                r = fut.result()
                eqd = _last_eq(tag)
                row = {
                    **eqd,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_dead_leg": int(r.get("n_dead_leg") or 0),
                    "n_mae_dom": int(r.get("n_mae_dom") or 0),
                    "n_div_exit": int(r.get("n_div_exit") or 0),
                    "delta_vs_ref": round(eqd["eq"] - BASE_EQ_REF, 1),
                    "ov_keys": {
                        k: ov.get(k)
                        for k in (
                            "mae_dom_ratio",
                            "mae_dom_min_hold_min",
                            "dead_leg_min",
                            "dead_leg_peak_cap",
                        )
                    },
                }
                results[tag] = row
                print(
                    f"  {tag} eq={row['eq']} d={row['delta_vs_ref']} "
                    f"dead={row['n_dead_leg']} mae_dom={row['n_mae_dom']}",
                    flush=True,
                )
            except Exception as e:
                results[tag] = {"error": str(e)}
                print(f"  FAIL {tag}: {e}", flush=True)
    ranked = sorted(
        (
            (k, v)
            for k, v in results.items()
            if isinstance(v, dict) and "eq" in v
        ),
        key=lambda kv: -float(kv[1]["eq"]),
    )
    payload = {
        "lab": LAB,
        "base_ref_eq": BASE_EQ_REF,
        "note": (
            "Exit knives from bare path diag (F_diag_bj01_bare_exit_path_jan_sep26). "
            "Stack on mild_thin+c1h1. Recommend/ledger untouched."
        ),
        "results": results,
        "ranked": [{"tag": k, **v} for k, v in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ranked": payload["ranked"]}, indent=2), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
