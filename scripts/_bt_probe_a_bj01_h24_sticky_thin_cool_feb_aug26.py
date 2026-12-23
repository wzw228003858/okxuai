# -*- coding: utf-8 -*-
"""A h24 knives vs ledger anchor Feb-Aug 1939.8.

Knives (leave-one and combo):
  base   — current A h24 stack
  sticky — bj01_day_side_sticky
  thin   — bj01_thin_skip_when_unreliable
  cool   — bj01_next_hour_cool_after_long_wash
  stc    — sticky + thin + cool

Does not write recommend/ledger unless all months pass and user later promotes.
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
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_A_bj01_h24_sticky_thin_cool_feb_aug26.json"
MONTHS = ["feb26", "mar26", "apr26", "may26", "jun26", "jul26", "aug26"]
REF = {
    "feb26": 197.7,
    "mar26": 456.1,
    "apr26": 333.4,
    "may26": 549.2,
    "jun26": 106.2,
    "jul26": 96.3,
    "aug26": 200.9,
}
REF_SUM = round(sum(REF.values()), 1)
MAX_WORKERS = max(1, min(8, (os.cpu_count() or 4) - 2))

KNIVES: list[tuple[str, dict]] = [
    ("base", {}),
    ("sticky", {"bj01_day_side_sticky": True}),
    ("thin", {"bj01_thin_skip_when_unreliable": True}),
    ("cool", {"bj01_next_hour_cool_after_long_wash": True}),
    (
        "stc",
        {
            "bj01_day_side_sticky": True,
            "bj01_thin_skip_when_unreliable": True,
            "bj01_next_hour_cool_after_long_wash": True,
        },
    ),
]


def _base_ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(
        {
            "bj01_entry_hours": tuple(range(24)),
            "bj01_wave_n": 8,
            "bj01_new_per_wave": 0,
            "max_slots": 8,
            "fixed_slot_frac": 0.9,
            "trail_1m_close": True,
            "min_abs_ret": 0.02,
            "major_up_policy": "",
            "major_up_thr_no_entry": False,
            "keep_trades": False,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _last_eq(tag: str, lab: str) -> float:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{tag}/{lab}"
    return round(float(last["已实现权益"]), 1)


def main() -> None:
    base = _base_ov()
    jobs = []
    for name, overlay in KNIVES:
        ov = dict(base)
        ov.update(overlay)
        tag = f"A_bj01_h24_{name}"
        for lab in MONTHS:
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            jobs.append((tag, "A", lab, ov, name))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} knives={len(KNIVES)} months={len(MONTHS)}",
        flush=True,
    )
    by: dict[str, dict] = {name: {"months": {}} for name, _ in KNIVES}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ov, knife = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(r["error"])
                eq = _last_eq(tag, lab)
                row = {
                    "eq": eq,
                    "ref": REF.get(lab),
                    "delta": round(eq - float(REF.get(lab) or 0), 1),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_bj01_sticky_use": int(r.get("n_bj01_sticky_use") or 0),
                    "n_bj01_sticky_set": int(r.get("n_bj01_sticky_set") or 0),
                    "n_bj01_sticky_clear": int(r.get("n_bj01_sticky_clear") or 0),
                    "n_bj01_thin_skip_unrel": int(r.get("n_bj01_thin_skip_unrel") or 0),
                    "n_skip_bj01_next_hour_cool": int(
                        r.get("n_skip_bj01_next_hour_cool") or 0
                    ),
                }
                by[knife]["months"][lab] = row
                print(
                    f"  {knife}/{lab} eq={eq} Δ={row['delta']} "
                    f"ent={row['n_enter']} sticky={row['n_bj01_sticky_use']} "
                    f"thin_bypass={row['n_bj01_thin_skip_unrel']} "
                    f"cool={row['n_skip_bj01_next_hour_cool']}",
                    flush=True,
                )
            except Exception as e:
                by[knife]["months"][lab] = {"error": str(e)}
                print(f"  FAIL {knife}/{lab}: {e}", flush=True)

    for name, _ in KNIVES:
        months = by[name]["months"]
        eqs = []
        ok = True
        for lab in MONTHS:
            cell = months.get(lab) or {}
            if cell.get("eq") is None:
                ok = False
                break
            eqs.append(float(cell["eq"]))
        if ok:
            s = round(sum(eqs), 1)
            by[name]["sum"] = s
            by[name]["sum_delta"] = round(s - REF_SUM, 1)
            by[name]["worst_month_delta"] = round(
                min(float((months[lab] or {}).get("delta") or 0) for lab in MONTHS), 1
            )
        else:
            by[name]["sum"] = None
            by[name]["sum_delta"] = None

    OUT.write_text(
        json.dumps(
            {
                "note": "A h24 sticky/thin/cool probe feb-aug26 vs ledger 1939.8",
                "ref_sum": REF_SUM,
                "ref": REF,
                "months": MONTHS,
                "knives": by,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    for name, _ in KNIVES:
        print(
            f"  SUMMARY {name} sum={by[name].get('sum')} "
            f"Δ={by[name].get('sum_delta')} worstΔ={by[name].get('worst_month_delta')}",
            flush=True,
        )


if __name__ == "__main__":
    main()
