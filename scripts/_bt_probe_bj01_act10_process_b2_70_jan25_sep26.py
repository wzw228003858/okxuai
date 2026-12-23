# -*- coding: utf-8 -*-
"""台账月表：fade3 基线叠过程版 act10_exit（below2≥70）。

阴跌→反抽→再阴跌事件触发；不改台账/实盘 recommend。
对照 REF = 现台账 bj01_fade3。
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
OUT = FLOW / "F_probe_bj01_act10_process_b2_70_jan25_sep26.json"
NOTE = (
    "2026-10-20 过程版 act10_exit below2≥70 叠 fade3 基线。"
    "软峰[1%,2%)首2h；峰后≥4h+深≤-2%+below-2%≥70根认反抽；"
    "再阴跌≥1h红分≥52%；收盘≤起涨且rc≤-2%；未收复峰。每月重开500。不改台账/实盘。"
)

MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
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

# 现台账 bj01_fade3
REF = {
    "jan25": 524.7,
    "feb25": 658.1,
    "mar25": 339.9,
    "apr25": 847.1,
    "may25": 504.8,
    "jun25": 677.5,
    "jul25": 1592.8,
    "aug25": 280.2,
    "sep25": 420.8,
    "oct25": 970.9,
    "nov25": 418.2,
    "dec25": 551.8,
    "jan26": 1512.0,
    "feb26": 465.8,
    "mar26": 593.0,
    "apr26": 1145.1,
    "may26": 1345.4,
    "jun26": 1520.4,
    "jul26": 659.5,
    "aug26": 442.2,
    "sep26": 593.4,
}

TAG = "A_bj01_sm_slv06_act10p70"
FRAC = 0.6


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
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
    ov["act10_exit"] = True
    ov["soft_peak_mae_thr"] = 0.0
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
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
        "eq_trade": round(float(last.get("交易仓权益") or last["已实现权益"]), 1),
        "vault": round(float(last.get("保险柜") or 0), 1),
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
    jobs = []
    for lab in MONTHS:
        if _csv_ok(TAG, lab):
            continue
        jobs.append((TAG, "A", lab, ov, "1m"))

    workers = _workers(len(jobs) or 1)
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=act10_process_b2_70 "
        f"vs ledger sum={sum(REF.values()):.1f}",
        flush=True,
    )
    by: dict[str, dict] = {}
    for lab in MONTHS:
        if _csv_ok(TAG, lab):
            le = _last_eq(TAG, lab)
            by[lab] = {
                **le,
                "ledger_eq": REF[lab],
                "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                "cached": True,
            }
    if jobs:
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
                            f"csv incomplete {tag}/{lab} "
                            f"last={_last_eq(tag, lab).get('end')}"
                        )
                    le = _last_eq(tag, lab)
                    row = {
                        **le,
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_act10_exit": int(r.get("n_act10_exit") or 0),
                        "n_fade3_exit": int(r.get("n_fade3_exit") or 0),
                        "ledger_eq": REF[lab],
                        "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                    }
                    by[lab] = row
                    print(
                        f"  a10/{lab} eq={row['eq']}({row['dd']}) "
                        f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                        f"act10={row['n_act10_exit']} fade3={row['n_fade3_exit']} "
                        f"ent={row['n_enter']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL a10/{lab}: {e}", flush=True)

    eqs = []
    deltas = []
    for lab in MONTHS:
        row = by.get(lab) or {}
        if "error" in row or "eq" not in row:
            continue
        eqs.append(float(row["eq"]))
        deltas.append(float(row["delta"]))
    summary = {
        "note": NOTE,
        "tag": TAG,
        "params": {
            "act10_exit": True,
            "below2_min": 70,
            "grind_min_h": 4,
            "regrind_min_h": 1,
            "regrind_red": 0.52,
        },
        "n_ok": len(eqs),
        "sum_eq": round(sum(eqs), 1) if eqs else None,
        "sum_ledger": round(sum(REF[m] for m in MONTHS), 1),
        "sum_delta": round(sum(deltas), 1) if deltas else None,
        "chain": round(_chain(eqs), 1) if len(eqs) == len(MONTHS) else None,
        "chain_ledger": round(_chain([REF[m] for m in MONTHS]), 1),
        "worst_delta": round(min(deltas), 1) if deltas else None,
        "by_lab": by,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"OUT {OUT} ok={summary['n_ok']}/{len(MONTHS)} "
        f"sum={summary['sum_eq']} vs {summary['sum_ledger']} "
        f"Δ={summary['sum_delta']} chain={summary['chain']} "
        f"worstΔ={summary['worst_delta']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
