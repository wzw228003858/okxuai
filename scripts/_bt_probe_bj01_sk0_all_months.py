# -*- coding: utf-8 -*-
"""Fill sk0 (no board-head skip) for all D ledger months jan–sep26. Probe only."""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_WORKERS"] = os.environ.get("BT_WORKERS") or "8"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import _bt_probe_bj01_rank_vs_amp as probe  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = probe.FLOW
TAG = "A_bj01_rva_sk0"
OUT = FLOW / "F_probe_bj01_rva_sk0_jan_sep26.json"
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
# D 打板基线双跳台账锚
BASE_REF = {
    "jan26": 194.5,
    "feb26": 4073.5,
    "mar26": 1638.7,
    "apr26": 3036.6,
    "may26": 500.8,
    "jun26": 2717.4,
    "jul26": 756.1,
    "aug26": 1730.1,
    "sep26": 882.9,
}
WORKERS = max(1, min(9, int(os.environ.get("BT_WORKERS") or 8)))
SK0_OV = {
    "skip_board_head": 0,
    "bj01_enter_head_skip": True,
    "bj01_entry_skip_abs_ret": 0.0,
}


def _csv_ok(lab: str) -> bool:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    n = 0
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
            n += 1
    if not last:
        return False
    return str(last.get("日期") or "") == MONTH_END[lab] and n >= 27


def _last_eq_dd(lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty {lab}")
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(probe.BASE_OV)
    ov.update(SK0_OV)

    todo = [m for m in MONTHS if not _csv_ok(m)]
    print(
        f"sk0 fill todo={todo} keep={[m for m in MONTHS if m not in todo]} workers={WORKERS}",
        flush=True,
    )
    if todo:
        jobs = []
        for lab in todo:
            p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            jobs.append((TAG, "A", lab, ov, "1m"))
        t0 = time.perf_counter()
        wins = [ovn._win(j[2]) for j in jobs]
        keep = min(ovn._ms(w[1]) for w in wins)
        last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
        with ProcessPoolExecutor(
            max_workers=min(WORKERS, len(jobs)),
            initializer=ovn._init,
            initargs=(keep, last),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                r = fut.result()
                print(
                    "DONE",
                    r.get("key"),
                    "eq",
                    r.get("equity_end"),
                    "err",
                    r.get("error"),
                    flush=True,
                )
        print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)

    got = {}
    print("\n=== sk0 vs D baseline (double-skip) ===", flush=True)
    print(
        "month   sk0      base     Δ",
        flush=True,
    )
    sum_sk0 = 0.0
    sum_base = 0.0
    for lab in MONTHS:
        eq, dd, end = _last_eq_dd(lab)
        ref = BASE_REF[lab]
        d = eq - ref
        ok = end == MONTH_END[lab]
        got[lab] = {
            "eq": round(eq, 1),
            "dd": round(dd, 2),
            "end": end,
            "complete": ok,
            "ref_base": ref,
            "delta": round(d, 1),
        }
        sum_sk0 += eq
        sum_base += ref
        print(
            f"{lab}  {eq:7.1f}  {ref:7.1f}  {d:+8.1f}  end={end} ok={ok}",
            flush=True,
        )
    print(
        f"SUM    {sum_sk0:7.1f}  {sum_base:7.1f}  {sum_sk0 - sum_base:+8.1f}",
        flush=True,
    )
    payload = {
        "note": "sk0=skip_board_head=0 + enter_head_skip; probe only",
        "tag": TAG,
        "months": got,
        "sum_sk0": round(sum_sk0, 1),
        "sum_base": round(sum_base, 1),
        "sum_delta": round(sum_sk0 - sum_base, 1),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
