# -*- coding: utf-8 -*-
"""Probe: ct30 shape only while the leg is still under 60 minutes.

fpA extras except depth: no window touch, last-15 net >=2%. Flat only when
hold is still < 60 min (the 30-min window is the shape itself). Depth off.
keep_trades on to check whether a cut later would have trailed.
Recommend/ledger untouched.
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
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_sm08L_ct_h60_oct25_sep26.json"
NOTE = (
    "2026-10-16 h60：ct30 + 窗内未摸回开仓价 + 近15根净跌≥2%。"
    "只在持仓还不到 60 分钟时平。深度关闭。不改实盘。"
)

MONTHS = [
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26",
    "apr26", "may26", "jun26", "jul26", "aug26", "sep26",
]

REF = {
    "oct25": 784.8, "nov25": 360.3, "dec25": 636.4, "jan26": 1303.7,
    "feb26": 343.5, "mar26": 457.1, "apr26": 1213.6, "may26": 1263.1,
    "jun26": 1502.8, "jul26": 612.6, "aug26": 476.9, "sep26": 574.4,
}

KIND = "h60"
TAG = "A_bj01_sm_h60"
EXTRA = {
    "ct_shape_min": 30,
    "ct_shape_peak_cap": 0.01,
    "ct_shape_stuck_rc": 0.01,
    "ct_shape_close_rc": 0.03,
    "ct_shape_min_mae": 0.03,
    "ct_shape_win_down": 15,
    "ct_shape_win_net": 0.01,
    "ct_shape_long_only": True,
    "ct_shape_net_last": 0.02,
    "ct_shape_no_touch": True,
    "ct_shape_min_depth": 0.0,
    "ct_shape_max_hold_min": 60,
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
    ov.update(EXTRA)
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = True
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
    ov = _ov()
    assert abs(float(ov["ct_shape_max_hold_min"]) - 60) < 1e-12
    assert float(ov["ct_shape_min_depth"]) == 0.0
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
        f"jobs={len(jobs)} workers={workers} knife=h60 "
        f"vs ledger sum={sum(REF.values()):.1f}",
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
            tag, _b, lab, _ovk, _p = futs[fut]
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
                    "n_ct_shape": int(r.get("n_ct_shape") or 0),
                    "ledger_eq": REF[lab],
                    "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                }
                by[lab] = row
                print(
                    f"  {KIND}/{lab} eq={row['eq']}({row['dd']}) "
                    f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                    f"ent={row['n_enter']} trail={row['n_trail']} "
                    f"sm={row['n_shallow_mae']} ct={row['n_ct_shape']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {KIND}/{lab}: {e}", flush=True)

    done = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    summary: dict = {"by_month": by, "done": done}
    if done:
        eqs = [float(by[lab]["eq"]) for lab in done]
        deltas = {lab: float(by[lab]["delta"]) for lab in done}
        worst = min(done, key=lambda lab: deltas[lab])
        summary.update(
            {
                "sum_new": round(sum(eqs), 1),
                "sum_old": round(sum(REF[lab] for lab in done), 1),
                "sum_delta": round(sum(eqs) - sum(REF[lab] for lab in done), 1),
                "chain_new": round(_chain(eqs), 1) if len(done) == len(MONTHS) else None,
                "chain_old": round(_chain([REF[m] for m in MONTHS]), 1),
                "worst": {"lab": worst, "delta": round(deltas[worst], 1)},
                "n_ct_shape": sum(int(by[lab].get("n_ct_shape") or 0) for lab in done),
            }
        )
        print(
            f"== {KIND} sumΔ={summary['sum_delta']:+.1f} "
            f"worst={worst}{deltas[worst]:+.1f} ct_n={summary['n_ct_shape']}",
            flush=True,
        )
    OUT.write_text(
        json.dumps(
            {"note": NOTE, "months": MONTHS, "base_ref_sum": round(sum(REF.values()), 1), **summary},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
