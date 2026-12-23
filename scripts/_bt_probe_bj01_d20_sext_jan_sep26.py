# -*- coding: utf-8 -*-
"""Jan–Sep26: short-only prior-1H WITH-ext skip on D d20. Recommend untouched.

Both-side e03/e04 smashed Apr (5166→143). This knife only skips shorts that
already dumped last 1H (Mar PIPPIN-shaped); longs still chase. Flag default off.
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
OUT = FLOW / "F_probe_bj01_d20_sext_jan_sep26.json"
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

BASE_REF = {
    "jan26": 1163.8,
    "feb26": 179.7,
    "mar26": 337.7,
    "apr26": 5166.0,
    "may26": 2122.5,
    "jun26": 1658.7,
    "jul26": 967.5,
    "aug26": 492.4,
    "sep26": 1290.9,
}

KNIVES = [
    ("base", {"entry_skip_prior1h_ext": 0.0}),
    (
        "s03",
        {
            "entry_skip_prior1h_ext": 0.03,
            "entry_skip_prior1h_ext_short_only": True,
        },
    ),
    (
        "s04",
        {
            "entry_skip_prior1h_ext": 0.04,
            "entry_skip_prior1h_ext_short_only": True,
        },
    ),
]


def _tag(name: str) -> str:
    if name == "base":
        return "A_bj01_p1x_base"
    return f"A_bj01_sext_{name}"


def _name_from_tag(tag: str) -> str:
    if tag == "A_bj01_p1x_base":
        return "base"
    return tag.replace("A_bj01_sext_", "")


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
            "bj01_pad_other": True,
            "bj01_dom_amp_ratio": 2.0,
            "bj01_skip_h1_after_h0_long_div": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
            "entry_skip_prior1h_ext": 0.0,
            "entry_skip_prior1h_ext_short_only": False,
            "keep_trades": False,
            "stop_at_min_eq": False,
        }
    )
    ov.update(extra)
    return ov


MONTH_END = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "mar26": "2026-03-31",
    "apr26": "2026-04-30",
    "may26": "2026-05-31",
    "jun26": "2026-06-30",
    "jul26": "2026-07-31",
    "aug26": "2026-08-31",
    "sep26": "2026-09-30",
}


def _csv_complete(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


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
        "end": last.get("日期"),
    }


def main() -> None:
    jobs = []
    by_knife: dict[str, dict] = {n: {} for n, _ in KNIVES}
    for name, extra in KNIVES:
        for lab in MONTHS:
            tag = _tag(name)
            if _csv_complete(tag, lab):
                by_knife[name][lab] = {
                    **_last_eq(tag, lab),
                    "n_enter": 0,
                    "n_sl": 0,
                    "n_trail": 0,
                    "n_skip_ext": 0,
                    "resumed": True,
                }
                print(
                    f"  skip done {name}/{lab} eq={by_knife[name][lab]['eq']}",
                    flush=True,
                )
                continue
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = max(1, min(MAX_WORKERS, len(jobs) or 1))
    keep_ms = ovn._ms(ovn._win("jan26")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    if jobs:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                tag, _b, lab, _ovk, _p = futs[fut]
                name = _name_from_tag(tag)
                try:
                    r = fut.result()
                    eqd = _last_eq(tag, lab)
                    row = {
                        **eqd,
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_skip_ext": int(r.get("n_skip_prior1h_ext") or 0),
                    }
                    by_knife[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                        f"skip_ext={row['n_skip_ext']}",
                        flush=True,
                    )
                except Exception as e:
                    by_knife[name][lab] = {"error": str(e)}
                    print(f"  FAIL {name}/{lab}: {e}", flush=True)

    summary = {}
    for name, months in by_knife.items():
        eqs = [
            float((months.get(lab) or {}).get("eq", float("nan"))) for lab in MONTHS
        ]
        ok = [e for e in eqs if e == e]
        summary[name] = {
            "months": {lab: months.get(lab) for lab in MONTHS},
            "eqs": [None if e != e else round(e, 1) for e in eqs],
            "sum": round(sum(ok), 1) if len(ok) == len(MONTHS) else None,
            "n_ok": len(ok),
        }
    base_sum = summary.get("base", {}).get("sum")
    for name, s in summary.items():
        if base_sum is not None and s.get("sum") is not None:
            s["delta_sum"] = round(float(s["sum"]) - float(base_sum), 1)
            be = summary["base"]["eqs"]
            s["deltas"] = [
                None
                if a is None or b is None
                else round(float(a) - float(b), 1)
                for a, b in zip(s["eqs"], be)
            ]
            negs = [d for d in s["deltas"] if d is not None and d < 0]
            s["worst_delta"] = min(negs) if negs else 0.0
            s["n_neg_months"] = len(negs)

    payload = {
        "note": (
            "d20 + short-only skip last-1H already-with dump. "
            "Recommend untouched (thr=0, short_only default False)."
        ),
        "base_ref_ledger": BASE_REF,
        "months": MONTHS,
        "summary": summary,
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
