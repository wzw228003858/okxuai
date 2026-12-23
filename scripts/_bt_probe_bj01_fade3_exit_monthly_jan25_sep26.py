# -*- coding: utf-8 -*-
"""台账月表对照：现基线 park4 + fade3_exit（默认关，这里打开）。

下一小时最后一根 1 分钟收盘平多：第15分钟收盘低于开仓价，峰值在 [1%, 3%)，
第15分钟之后到这根的最高影线仍 <= -1%，开仓小时收阴且下一小时收盘仍更低。
每月重开 500。不改台账/实盘。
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
OUT = FLOW / "F_probe_bj01_fade3_exit_monthly_jan25_sep26.json"
NOTE = (
    "2026-10-19 fade3_exit 叠 park4 基线。下一小时最后一根1m收盘平多："
    "第15分钟收盘低于开仓价、峰值[1%,3%)、第15分钟后到这根最高影线仍<=-1%、"
    "开仓小时收阴且下一小时收盘仍低于该小时收盘。每月重开 500。不改台账/实盘。"
)

MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]

# 现台账 bj01_park4。
REF = {
    "jan25": 468.8, "feb25": 658.4, "mar25": 339.9, "apr25": 847.1,
    "may25": 504.8, "jun25": 677.5, "jul25": 1592.8, "aug25": 280.2,
    "sep25": 420.8, "oct25": 970.9, "nov25": 418.2, "dec25": 530.1,
    "jan26": 1512.0, "feb26": 465.8, "mar26": 593.0, "apr26": 1145.1,
    "may26": 1345.4, "jun26": 1520.4, "jul26": 659.5, "aug26": 442.2,
    "sep26": 593.4,
}

TAG = "A_bj01_sm_slv06_fade3"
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
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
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
        f"jobs={len(jobs)} workers={workers} knife=fade3_exit "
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
                            f"csv incomplete {tag}/{lab} last={_last_eq(tag, lab).get('end')}"
                        )
                    le = _last_eq(tag, lab)
                    row = {
                        **le,
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_ct_shape": int(r.get("n_ct_shape") or 0),
                        "n_vh_exit": int(r.get("n_vh_exit") or 0),
                        "n_park4_exit": int(r.get("n_park4_exit") or 0),
                        "n_fade3_exit": int(r.get("n_fade3_exit") or 0),
                        "ledger_eq": REF[lab],
                        "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                    }
                    by[lab] = row
                    print(
                        f"  f3/{lab} eq={row['eq']}({row['dd']}) "
                        f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                        f"fade3={row['n_fade3_exit']} vh={row['n_vh_exit']} "
                        f"park4={row['n_park4_exit']} ent={row['n_enter']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL f3/{lab}: {e}", flush=True)

    done = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    summary: dict = {"by_month": by, "done": done, "note": NOTE}
    if done:
        eqs = [float(by[lab]["eq"]) for lab in done]
        deltas = {lab: float(by[lab]["delta"]) for lab in done}
        worst = min(done, key=lambda lab: deltas[lab])
        summary.update(
            {
                "sum_new": round(sum(eqs), 1),
                "sum_base": round(sum(REF[lab] for lab in done), 1),
                "sum_delta": round(sum(eqs) - sum(REF[lab] for lab in done), 1),
                "chain_new": round(_chain(eqs), 1) if len(done) == len(MONTHS) else None,
                "chain_base": round(_chain([REF[m] for m in MONTHS]), 1),
                "worst": {"lab": worst, "delta": round(deltas[worst], 1)},
                "n_fade3_exit": sum(int(by[lab].get("n_fade3_exit") or 0) for lab in done),
            }
        )
        print(
            f"== f3 sum={summary['sum_new']} Δ={summary['sum_delta']:+.1f} "
            f"chain={summary.get('chain_new')} worst={worst}{deltas[worst]:+.1f} "
            f"fires={summary['n_fade3_exit']} done={len(done)}/{len(MONTHS)}",
            flush=True,
        )
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
