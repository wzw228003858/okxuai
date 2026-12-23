# -*- coding: utf-8 -*-
"""Jan–Sep26: expand Sep blag-nbhd winners b5_04 / b4_02.

Reuse base + blag4_03 from F_probe_bj01_entry_blag_jan_sep26.json (same stack).
Recommend untouched.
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
OUT = FLOW / "F_probe_bj01_entry_blag_nbhd_jan_sep26.json"
PRIOR = FLOW / "F_probe_bj01_entry_blag_jan_sep26.json"
MAX_WORKERS = 6
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]

# Sep winners to expand (name -> kwargs)
NEW = [
    ("b5_04", {"entry_btc_lag_skip": 0.004, "entry_btc_lag_min": 5}),
    ("b4_02", {"entry_btc_lag_skip": 0.002, "entry_btc_lag_min": 4}),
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


def _last_eq(tag: str, lab: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{tag}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
    }


def _pack(eqs: list[float], base_eqs: list[float]) -> dict:
    deltas = [round(a - b, 1) for a, b in zip(eqs, base_eqs)]
    negs = [d for d in deltas if d < 0]
    return {
        "eqs": eqs,
        "sum": round(sum(eqs), 1),
        "deltas": deltas,
        "delta_sum": round(sum(deltas), 1),
        "worst_delta": min(negs) if negs else 0.0,
        "n_neg_months": len(negs),
    }


def main() -> None:
    prior = json.loads(PRIOR.read_text(encoding="utf-8"))
    base_eqs = list(prior["summary"]["base"]["eqs"])
    b403_eqs = list(prior["summary"]["blag4_03"]["eqs"])
    assert len(base_eqs) == len(MONTHS)

    jobs = []
    for name, extra in NEW:
        for lab in MONTHS:
            tag = f"A_bj01_bnb_{name}"
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("jan26")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} (reuse base+b4_03)", flush=True)
    by_knife: dict[str, dict] = {n: {} for n, _ in NEW}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            name = tag.replace("A_bj01_bnb_", "")
            try:
                r = fut.result()
                eqd = _last_eq(tag, lab)
                row = {
                    **eqd,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                }
                by_knife[name][lab] = row
                print(
                    f"  {name}/{lab} eq={row['eq']} "
                    f"ent={row['n_enter']} sl={row['n_sl']}",
                    flush=True,
                )
            except Exception as e:
                by_knife[name][lab] = {"error": str(e)}
                print(f"  FAIL {name}/{lab}: {e}", flush=True)

    summary = {
        "base": _pack(base_eqs, base_eqs),
        "b4_03": _pack(b403_eqs, base_eqs),
    }
    for name, months in by_knife.items():
        eqs = []
        for lab in MONTHS:
            m = months.get(lab) or {}
            eqs.append(float(m["eq"]) if "eq" in m else float("nan"))
        if any(e != e for e in eqs):
            summary[name] = {
                "eqs": [None if e != e else e for e in eqs],
                "n_ok": sum(1 for e in eqs if e == e),
                "error": "incomplete",
            }
        else:
            summary[name] = _pack(eqs, base_eqs)

    payload = {
        "note": (
            "Sep nbhd expand: b5_04 (0.4%/5m), b4_02 (0.2%/4m). "
            "base+b4_03 reused from prior blag jan-sep. Recommend untouched."
        ),
        "months": MONTHS,
        "summary": summary,
        "params": {
            "b4_03": {"skip": 0.003, "min": 4},
            "b5_04": {"skip": 0.004, "min": 5},
            "b4_02": {"skip": 0.002, "min": 4},
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                k: {
                    "sum": v.get("sum"),
                    "delta_sum": v.get("delta_sum"),
                    "worst_delta": v.get("worst_delta"),
                    "n_neg_months": v.get("n_neg_months"),
                    "eqs": v.get("eqs"),
                    "deltas": v.get("deltas"),
                }
                for k, v in summary.items()
            },
            indent=2,
        ),
        flush=True,
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
