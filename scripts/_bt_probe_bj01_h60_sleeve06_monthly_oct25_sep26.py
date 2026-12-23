# -*- coding: utf-8 -*-
"""D 打板基线 + 保险柜 f=0.6：台账同口径按月重开 500（oct25–sep26）。

仓位按 500+0.6×(总权益−500)；月末格用总权益。跑完写 seed 并 rebuild D 台账。
不改 recommend / 打板基线月表。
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
import _rebuild_d_stars_ledger as dled  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_h60_sleeve06_monthly_oct25_sep26.json"
SEED = FLOW / "F_OLDPATH_BJ01_SLEEVE06_A_SEED.json"
NOTE = (
    "2026-10-17 保险柜月表：打板基线栈 + risk_sleeve_frac=0.6，"
    "每月重开种子 500；格=月末总权益。"
)

MONTHS = [
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26",
    "apr26", "may26", "jun26", "jul26", "aug26", "sep26",
]

# 打板基线（无保险柜）对照
REF = {
    "oct25": 931.5, "nov25": 373.2, "dec25": 471.0, "jan26": 1303.7,
    "feb26": 492.1, "mar26": 464.0, "apr26": 1261.7, "may26": 1464.1,
    "jun26": 1708.3, "jul26": 612.6, "aug26": 526.4, "sep26": 574.4,
}

TAG = "A_bj01_sm_slv06"
FRAC = 0.6
COOL = "bj01_sleeve06"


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
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
    assert int(ov.get("ct_shape_min") or 0) == 30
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


def _write_seed(by: dict[str, dict]) -> None:
    cool_blob: dict[str, dict] = {}
    for lab in MONTHS:
        row = by.get(lab) or {}
        if row.get("eq") is None:
            continue
        cool_blob[lab] = {
            "eq": float(row["eq"]),
            "dd": float(row["dd"]),
            "src": [f"runs/bt_flows/F_overnight_{TAG}_{lab}_daily.csv"],
            "note": NOTE,
            "complete": True,
            "early_stop": False,
            "end": row.get("end"),
            "eq_trade": row.get("eq_trade"),
            "vault": row.get("vault"),
        }
    SEED.write_text(
        json.dumps(
            {"a5g05_cs2_mfb10": {COOL: cool_blob}, "_settings": {"risk_sleeve_frac": FRAC}},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {SEED}", flush=True)


def main() -> None:
    ov = _ov()
    jobs = []
    for lab in MONTHS:
        p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
        jobs.append((TAG, "A", lab, ov, "1m"))

    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=sleeve06 "
        f"vs baseline sum={sum(REF.values()):.1f}",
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
                    "n_ct_shape": int(r.get("n_ct_shape") or 0),
                    "ledger_eq": REF[lab],
                    "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                }
                by[lab] = row
                print(
                    f"  sleeve/{lab} eq={row['eq']}({row['dd']}) "
                    f"trade={row['eq_trade']} vault={row['vault']} "
                    f"vs {row['ledger_eq']} Δ={row['delta']:+.1f} "
                    f"ent={row['n_enter']} trail={row['n_trail']} ct={row['n_ct_shape']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL sleeve/{lab}: {e}", flush=True)

    done = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    summary: dict = {"by_month": by, "done": done}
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
            }
        )
        print(
            f"== sleeve06 sum={summary['sum_new']} Δ={summary['sum_delta']:+.1f} "
            f"chain={summary.get('chain_new')} worst={worst}{deltas[worst]:+.1f}",
            flush=True,
        )
    OUT.write_text(
        json.dumps(
            {
                "note": NOTE,
                "months": MONTHS,
                "risk_sleeve_frac": FRAC,
                "base_ref_sum": round(sum(REF.values()), 1),
                **summary,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    if len(done) == len(MONTHS):
        _write_seed(by)
        dled.main()
    else:
        print(f"skip seed/rebuild: done={len(done)}/{len(MONTHS)}", flush=True)


if __name__ == "__main__":
    main()
