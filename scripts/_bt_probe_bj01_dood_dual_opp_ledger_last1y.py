# -*- coding: utf-8 -*-
"""探针：dood + entry_dual_opposite（trail 保留），台账月最近1年。

月：oct25–sep26（各月种子500+保险柜0.6）；workers=4。
对照台账打板基线 bj01_dood。不改台账/实盘。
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
os.environ["BT_WORKERS"] = "4"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_dood_dual_opp_ledger_oct25_sep26.json"
NOTE = (
    "2026-12-03 dood+entry_dual_opposite（同币多空各半、占2槽、留trail）；"
    "台账月 oct25–sep26；种子500+保险柜0.6；未改台账/实盘。"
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

# 台账打板基线 bj01_dood（F_D_STARS_LEDGER）
REF = {
    "oct25": 947.7,
    "nov25": 514.4,
    "dec25": 828.5,
    "jan26": 1508.4,
    "feb26": 465.8,
    "mar26": 584.7,
    "apr26": 1307.5,
    "may26": 1486.2,
    "jun26": 1634.8,
    "jul26": 865.7,
    "aug26": 442.2,
    "sep26": 828.5,
}

TAG = "A_bj01_sm_slv06_dood_dual"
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
    ov["wif_exit"] = True
    ov["aave_exit"] = True
    ov["aixbt_exit"] = True
    ov["pnut_exit"] = True
    ov["fart_exit"] = True
    ov["bera_exit"] = True
    ov["cap_exit"] = True
    ov["dood_exit"] = True
    ov["ct_shape_min_peak"] = 0.002
    ov["ct_shape_min_hold_min"] = 40.0
    ov["soft_peak_mae_thr"] = 0.0
    ov["entry_dual_opposite"] = True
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


def _row_from_disk(tag: str, lab: str, r: dict | None = None) -> dict:
    le = _last_eq(tag, lab)
    r = r or {}
    return {
        **le,
        "n_enter": int(r.get("n_enter") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_enter_dual_opp": int(r.get("n_enter_dual_opp") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "ledger_eq": REF[lab],
        "delta": round(float(le["eq"]) - float(REF[lab]), 1),
    }


def main() -> None:
    resume = os.environ.get("BT_RESUME", "1") != "0"
    ov = _ov()
    assert bool(ov.get("entry_dual_opposite"))
    jobs = []
    by: dict[str, dict] = {}
    for lab in MONTHS:
        if resume and _csv_ok(TAG, lab):
            row = _row_from_disk(TAG, lab)
            by[lab] = row
            print(
                f"  KEEP dual/{lab} eq={row['eq']}({row['dd']}) "
                f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                f"dual={row['n_enter_dual_opp']}",
                flush=True,
            )
            continue
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        jobs.append((TAG, "A", lab, ov, "1m"))

    workers = _workers(len(jobs)) if jobs else 0
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=entry_dual_opposite "
        f"kept={len(by)} vs ledger sum={sum(REF.values()):.1f}",
        flush=True,
    )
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
                    row = _row_from_disk(tag, lab, r)
                    by[lab] = row
                    print(
                        f"  dual/{lab} eq={row['eq']}({row['dd']}) "
                        f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                        f"enter={row['n_enter']} dual={row['n_enter_dual_opp']} "
                        f"trail={row['n_trail']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL dual/{lab}: {e}", flush=True)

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
        "entry_dual_opposite": True,
        "months": MONTHS,
        "n_ok": len(eqs),
        "sum_eq": round(sum(eqs), 1) if eqs else None,
        "sum_ledger": round(sum(REF[m] for m in MONTHS), 1),
        "sum_delta": round(sum(deltas), 1) if deltas else None,
        "chain": round(_chain(eqs), 1) if len(eqs) == len(MONTHS) else None,
        "chain_ledger": round(_chain([REF[m] for m in MONTHS]), 1),
        "worst_delta": round(min(deltas), 1) if deltas else None,
        "by_lab": by,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"\n{'lab':<8}{'eq':>8}{'dd':>7}{'ledger':>8}{'d':>8}"
        f"{'enter':>7}{'dual':>6}{'trail':>7}",
        flush=True,
    )
    for lab in MONTHS:
        row = by.get(lab) or {}
        if "error" in row:
            print(f"{lab:<8} FAIL {row['error']}", flush=True)
            continue
        print(
            f"{lab:<8}{row['eq']:>8.1f}{row['dd']:>7.1f}"
            f"{row['ledger_eq']:>8.1f}{row['delta']:>+8.1f}"
            f"{row.get('n_enter', 0):>7}{row.get('n_enter_dual_opp', 0):>6}"
            f"{row.get('n_trail', 0):>7}",
            flush=True,
        )
    print(
        f"\nOUT {OUT} ok={summary['n_ok']}/{len(MONTHS)} "
        f"sum={summary['sum_eq']} vs {summary['sum_ledger']} "
        f"d={summary['sum_delta']} chain={summary['chain']} "
        f"worst={summary['worst_delta']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
