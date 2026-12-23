# -*- coding: utf-8 -*-
"""Probe: D sm08L + dead_leg 120m / peak_cap 1% / long_only.

Path knife from dead-long diag: after 2h, if peak never reached 1% and mark
still red → flat. Longs only. Keeps baseline shallow_mae / divx / hours 0/1.
Does not patch the ledger or recommend. Workers default 2.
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
os.environ.setdefault("BT_WORKERS", "2")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_sm08L_dl2h_oct25_sep26.json"
TAG = "A_bj01_sm_dl2h"
NOTE = (
    "2026-10-13 打板基线叠死多腿：持仓满 2 小时、峰值仍<1%、还在亏 → 平。"
    "只挂多头。浅 MAE / 脱钩 / 小时 0/1 不动。"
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

LEDGER_EQ = {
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


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


MONTH_END = {lab: _month_end(lab) for lab in MONTHS}


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["dead_leg_min"] = 120.0
    ov["dead_leg_peak_cap"] = 0.01
    ov["dead_leg_long_only"] = True
    ov["entry_refill_wait_sec"] = 0.0
    return ov


def _last_eq(lab: str) -> dict:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{TAG}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
    }


def _csv_ok(lab: str) -> bool:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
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
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 2)))


def main() -> None:
    ov = _ov()
    assert float(ov.get("dead_leg_min")) == 120.0
    assert float(ov.get("dead_leg_peak_cap")) == 0.01
    assert ov.get("dead_leg_long_only") is True
    assert float(ov.get("shallow_mae_thr")) == 0.08
    jobs = []
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        jobs.append((TAG, "A", lab, ov, "1m"))
    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        "jobs={} workers={} dead_leg=120m peak_cap=0.01 long_only=1".format(
            len(jobs), workers
        ),
        flush=True,
    )
    by: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(str(r.get("error")))
                if not _csv_ok(lab):
                    raise RuntimeError(
                        f"csv incomplete {lab} last={_last_eq(lab).get('end')}"
                    )
                row = {
                    **_last_eq(lab),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_dead_leg": int(r.get("n_dead_leg") or 0),
                    "ledger_eq": LEDGER_EQ[lab],
                    "delta": round(float(_last_eq(lab)["eq"]) - float(LEDGER_EQ[lab]), 1),
                }
                by[lab] = row
                print(
                    f"  dl2h/{lab} eq={row['eq']}({row['dd']}) "
                    f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                    f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                    f"dead={row['n_dead_leg']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL dl2h/{lab}: {e}", flush=True)

    done = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    sum_new = sum(float(by[lab]["eq"]) for lab in done)
    sum_old = sum(LEDGER_EQ[lab] for lab in done)
    chain_new = (
        _chain([float(by[lab]["eq"]) for lab in done]) if len(done) == len(MONTHS) else None
    )
    chain_old = 29163.0
    worst = None
    if done:
        worst = min(done, key=lambda lab: float(by[lab]["delta"]))
    OUT.write_text(
        json.dumps(
            {
                "note": NOTE,
                "months": MONTHS,
                "sum_new": round(sum_new, 1),
                "sum_old": round(sum_old, 1),
                "sum_delta": round(sum_new - sum_old, 1),
                "chain_new": None if chain_new is None else round(chain_new, 1),
                "chain_old": chain_old,
                "worst": None
                if worst is None
                else {"lab": worst, "delta": by[worst]["delta"]},
                "dl2h": by,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"SUMMARY dl2h sum {sum_old:.1f}→{sum_new:.1f} Δ={sum_new - sum_old:+.1f} "
        f"chain={chain_new} worst={worst} "
        f"done={len(done)}/{len(MONTHS)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
