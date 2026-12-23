# -*- coding: utf-8 -*-
"""Sep26: blag4_03 neighborhood (thr × lookback). Recommend untouched.

Grid: skip ∈ {0.002, 0.003, 0.004} × min ∈ {3, 4, 5} + base.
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
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_entry_blag_nbhd_sep26.json"
MAX_WORKERS = 6
BASE_EQ_REF = 592.2

THRS = (0.002, 0.003, 0.004)
MINS = (3, 4, 5)


def _name(skip: float, mins: int) -> str:
    pct = int(round(skip * 1000))  # 2,3,4
    return f"b{mins}_{pct:02d}"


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
            "entry_btc_lag_skip": 0.0,
            "entry_btc_lag_min": 5,
            "shallow_mae_thr": 0.0,
            "dead_leg_min": 0.0,
            "mae_dom_ratio": 0.0,
            "keep_trades": False,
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
    }


def main() -> None:
    knives: list[tuple[str, dict]] = [("base", {})]
    for skip in THRS:
        for mins in MINS:
            knives.append(
                (
                    _name(skip, mins),
                    {"entry_btc_lag_skip": skip, "entry_btc_lag_min": mins},
                )
            )
    jobs = []
    for name, extra in knives:
        tag = f"A_bj01_bnb_{name}"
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
            name = tag.replace("A_bj01_bnb_", "")
            try:
                r = fut.result()
                eqd = _last_eq(tag)
                row = {
                    **eqd,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "delta_vs_ref": round(eqd["eq"] - BASE_EQ_REF, 1),
                    "skip": ov.get("entry_btc_lag_skip"),
                    "min": ov.get("entry_btc_lag_min"),
                }
                results[name] = row
                print(
                    f"  {name} eq={row['eq']} d={row['delta_vs_ref']} "
                    f"ent={row['n_enter']} sl={row['n_sl']}",
                    flush=True,
                )
            except Exception as e:
                results[name] = {"error": str(e)}
                print(f"  FAIL {name}: {e}", flush=True)
    ranked = sorted(
        ((k, v) for k, v in results.items() if "eq" in v),
        key=lambda kv: -float(kv[1]["eq"]),
    )
    # candidates for full-window: beat base and near/above blag4_03 Sep (882)
    payload = {
        "lab": LAB,
        "base_ref_eq": BASE_EQ_REF,
        "note": "blag neighborhood thr×min on mild_thin+c1h1. Recommend untouched.",
        "results": results,
        "ranked": [{"name": k, **v} for k, v in ranked],
        "expand_hint": [
            r["name"]
            for r in [{"name": k, **v} for k, v in ranked]
            if r["name"] != "base" and float(r.get("delta_vs_ref") or 0) >= 34
        ][:5],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ranked": payload["ranked"][:8], "expand_hint": payload["expand_hint"]}, indent=2))
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
