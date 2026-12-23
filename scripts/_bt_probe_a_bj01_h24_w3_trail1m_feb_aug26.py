# -*- coding: utf-8 -*-
"""A 探针：每波最多新开 3 只，总仓位仍 8。

对照台账每小时按 8 只补满（sum 1939.8）。移动止损显式关一分钟收盘改单，
与台账进程启动时的默认（秒级路径）一致。不改台账、不改 recommend。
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

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_A_bj01_h24_w3s8_feb_aug26.json"
TAG = "A_bj01_h24_w3s8"
NOTE = (
    "2026-10-08 A探针：D打板sm08L + 每小时0-23 + "
    "每波最多新开3 + 总仓8（每仓总权益×0.9/8）。"
    "trail_1m_close=False，对齐台账秒级路径。不改台账。"
)
MONTHS = ["feb26", "mar26", "apr26", "may26", "jun26", "jul26", "aug26"]
LEDGER = {
    "feb26": 197.7,
    "mar26": 456.1,
    "apr26": 333.4,
    "may26": 549.2,
    "jun26": 106.2,
    "jul26": 96.3,
    "aug26": 200.9,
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
    ov.update(
        {
            "bj01_entry_hours": tuple(range(24)),
            "bj01_wave_n": 3,
            "bj01_new_per_wave": 3,
            "max_slots": 8,
            "fixed_slot_frac": 0.9,
            "trail_1m_close": False,
            "min_abs_ret": 0.02,
            "major_up_policy": "",
            "major_up_thr_no_entry": False,
            "keep_trades": False,
        }
    )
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


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 6)))


def main() -> None:
    jobs = []
    ov = _ov()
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
        f"jobs={len(jobs)} workers={workers} tag={TAG} "
        f"hours=0-23 new_per_wave=3 slots=8 frac=0.9 trail_1m_close=0",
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
                    raise RuntimeError(r["error"])
                if not _csv_ok(lab):
                    raise RuntimeError(
                        f"csv incomplete {lab} last={_last_eq(lab).get('end')}"
                    )
                row = {
                    **_last_eq(lab),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "ledger": LEDGER[lab],
                    "d_eq": round(_last_eq(lab)["eq"] - LEDGER[lab], 1),
                }
                by[lab] = row
                print(
                    f"  {TAG}/{lab} eq={row['eq']} d={row['d_eq']:+} "
                    f"dd={row['dd']} ent={row['n_enter']} "
                    f"sl={row['n_sl']} trail={row['n_trail']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {TAG}/{lab}: {e}", flush=True)

    eqs = [by[lab].get("eq") for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    led = [LEDGER[lab] for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    summary = {
        "sum": round(sum(eqs), 1) if eqs else None,
        "ledger_sum": round(sum(led), 1) if led else None,
        "d_sum": round(sum(eqs) - sum(led), 1) if eqs else None,
    }
    OUT.write_text(
        json.dumps(
            {"note": NOTE, "months": MONTHS, "tag": TAG, "summary": summary, "by": by},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT} summary={summary}", flush=True)


if __name__ == "__main__":
    main()
