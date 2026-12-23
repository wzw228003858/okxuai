# -*- coding: utf-8 -*-
"""Probe: D sm08L + shallow_stuck (CT-like forever-red shallow peak).

CT 2026-10-15: peak forever 0.77%, close ≤−1% from ~01:05 with no reclaim;
g8 misses; soft8 overcuts trail. Knives (long only; keep baseline sm08L):
  st60 — peak<1% & close≤−1% for 60 consecutive closed 1m
  st90 — same for 90m

Does not patch recommend/ledger.
"""
from __future__ import annotations

import calendar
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
os.environ.setdefault("BT_WORKERS", "4")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_sm08L_stuck_oct25_sep26.json"
NOTE = (
    "2026-10-15 CT类早识别：峰仍<1% 且收盘≤−1% 连续N根已收盘1m → 平。"
    "只挂多；叠打板基线 sm08L。不改实盘。"
)

MONTHS = [
    "oct25",
    "nov25",
    "dec25",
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

REF = {
    "oct25": 784.8,
    "nov25": 360.3,
    "dec25": 636.4,
    "jan26": 1303.7,
    "feb26": 343.5,
    "mar26": 457.1,
    "apr26": 1213.6,
    "may26": 1263.1,
    "jun26": 1502.8,
    "jul26": 612.6,
    "aug26": 476.9,
    "sep26": 574.4,
}

KNIVES: list[tuple[str, str, dict]] = [
    (
        "st60",
        "A_bj01_sm_st60",
        {
            "shallow_stuck_min": 60,
            "shallow_stuck_peak_cap": 0.01,
            "shallow_stuck_rc": 0.01,
            "shallow_stuck_long_only": True,
        },
    ),
    (
        "st90",
        "A_bj01_sm_st90",
        {
            "shallow_stuck_min": 90,
            "shallow_stuck_peak_cap": 0.01,
            "shallow_stuck_rc": 0.01,
            "shallow_stuck_long_only": True,
        },
    ),
]


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


MONTH_END = {lab: _month_end(lab) for lab in MONTHS}


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(extra)
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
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
        "end": last.get("日期"),
    }


def _csv_ok(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _chain(eqs: list[float]) -> float:
    x = 500.0
    for eq in eqs:
        x *= float(eq) / 500.0
    return x


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 4)))


def main() -> None:
    ov_smoke = _ov(
        {
            "shallow_stuck_min": 60,
            "shallow_stuck_peak_cap": 0.01,
            "shallow_stuck_rc": 0.01,
            "shallow_stuck_long_only": True,
        }
    )
    assert float(ov_smoke["shallow_stuck_min"]) == 60
    assert float(ov_smoke.get("shallow_mae_thr")) == 0.08

    jobs = []
    for kind, tag, extra in KNIVES:
        ov = _ov(extra)
        for lab in MONTHS:
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            jobs.append((kind, tag, lab, ov))

    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knives=st60,st90 "
        f"shallow_stuck peak<1% rc<=-1% long_only vs ledger sum={sum(REF.values()):.1f}",
        flush=True,
    )

    by: dict[str, dict[str, dict]] = {k: {} for k, _, _ in KNIVES}
    packed = [(tag, "A", lab, ov, "1m") for _k, tag, lab, ov in jobs]
    meta = {(tag, lab): kind for kind, tag, lab, _ov in jobs}

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in packed}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            kind = meta[(tag, lab)]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(str(r.get("error")))
                if not _csv_ok(tag, lab):
                    raise RuntimeError(
                        f"csv incomplete {tag}/{lab} last={_last_eq(tag, lab).get('end')}"
                    )
                le = _last_eq(tag, lab)
                row = {
                    **le,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                    "n_shallow_stuck": int(r.get("n_shallow_stuck") or 0),
                    "ledger_eq": REF[lab],
                    "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                }
                by[kind][lab] = row
                print(
                    f"  {kind}/{lab} eq={row['eq']}({row['dd']}) "
                    f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                    f"ent={row['n_enter']} trail={row['n_trail']} "
                    f"sm={row['n_shallow_mae']} stuck={row['n_shallow_stuck']}",
                    flush=True,
                )
            except Exception as e:
                by[kind][lab] = {"error": str(e)}
                print(f"  FAIL {kind}/{lab}: {e}", flush=True)

    summary: dict = {
        "base_ref": {
            "sum": round(sum(REF.values()), 1),
            "chain": round(_chain([REF[m] for m in MONTHS]), 1),
            "months": REF,
        },
        "knife": {
            "shallow_stuck_peak_cap": 0.01,
            "shallow_stuck_rc": 0.01,
            "shallow_stuck_long_only": True,
            "variants": {"st60": 60, "st90": 90},
        },
    }
    for kind, _tag, _ex in KNIVES:
        done = [lab for lab in MONTHS if by.get(kind, {}).get(lab, {}).get("eq") is not None]
        if not done:
            summary[kind] = {"error": "no months", "by_month": by.get(kind, {})}
            continue
        eqs = [float(by[kind][lab]["eq"]) for lab in done]
        sum_new = sum(eqs)
        sum_old = sum(REF[lab] for lab in done)
        deltas = {lab: float(by[kind][lab]["delta"]) for lab in done}
        worst = min(done, key=lambda lab: deltas[lab])
        summary[kind] = {
            "sum_new": round(sum_new, 1),
            "sum_old": round(sum_old, 1),
            "sum_delta": round(sum_new - sum_old, 1),
            "chain_new": round(_chain(eqs), 1) if len(done) == len(MONTHS) else None,
            "chain_old": round(_chain([REF[m] for m in MONTHS]), 1),
            "worst": {"lab": worst, "delta": round(deltas[worst], 1)},
            "n_shallow_stuck": sum(
                int(by[kind][lab].get("n_shallow_stuck") or 0) for lab in done
            ),
            "by_month": by[kind],
            "done": done,
        }
        print(
            f"== {kind} sumΔ={summary[kind]['sum_delta']:+.1f} "
            f"worst={worst}{deltas[worst]:+.1f} stuck_n={summary[kind]['n_shallow_stuck']}",
            flush=True,
        )

    OUT.write_text(
        json.dumps({"note": NOTE, "months": MONTHS, **summary}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
