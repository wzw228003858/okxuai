# -*- coding: utf-8 -*-
"""Fill D living sm08L (t1mf/containment) for oct25–dec25. Recommend untouched.

jobs=3 workers≤6. Merge sidecar seed + rebuild F_D_STARS_LEDGER.
"""
from __future__ import annotations

import calendar
import csv
import json
import os
import subprocess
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
OUT = FLOW / "F_probe_bj01_sm08L_t1mf_oct_dec25.json"
# Match jan–sep26 ledger evidence tag (containment is default in bt_intrabar).
TAG = "A_bj01_sm_t1mf"
NOTE = (
    "2026-10-09 台账补 25年10–12 月；与 26 年格同栈 "
    "（containment/t1mf；市价 exit_slip 一次、费用 taker×2、funding 对冲关；"
    "1s 自 2026-05-01，本窗不拉 1s）"
)
MONTHS = ["oct25", "nov25", "dec25"]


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


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 3)))


def _patch_seed(by: dict) -> None:
    path = FLOW / "F_OLDPATH_BJ01_SM08L_A_SEED.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    star = next(k for k in raw if not str(k).startswith("_"))
    months = raw[star].setdefault("bj01_sm08L", {})
    for lab in MONTHS:
        cell = by[lab]
        months[lab] = {
            "eq": cell["eq"],
            "dd": cell["dd"],
            "src": cell["src"],
            "note": NOTE,
            "complete": True,
            "early_stop": False,
            "end": cell["end"],
        }
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"patched {path.name} (+oct25–dec25)", flush=True)


def main() -> None:
    jobs = []
    by: dict[str, dict] = {}
    ov = _ov()
    for lab in MONTHS:
        if _csv_ok(lab):
            by[lab] = {**_last_eq(lab), "resumed": True}
            print(f"  skip done sm08L/{lab} eq={by[lab]['eq']}", flush=True)
            continue
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        jobs.append((TAG, "A", lab, ov, "1m"))
    workers = _workers(len(jobs) or 1)
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    if jobs:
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
                    if not _csv_ok(lab):
                        raise RuntimeError(
                            f"csv incomplete {lab} last={_last_eq(lab).get('end')}"
                        )
                    row = {
                        **_last_eq(lab),
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                    }
                    by[lab] = row
                    print(
                        f"  sm08L/{lab} eq={row['eq']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL sm08L/{lab}: {e}", flush=True)

    OUT.write_text(
        json.dumps(
            {"note": NOTE, "months": MONTHS, "tag": TAG, "sm08L": by},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    if not all(by.get(lab, {}).get("eq") is not None for lab in MONTHS):
        print("incomplete — skip seed/rebuild", flush=True)
        return
    _patch_seed(by)
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_d_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print(f"rebuild exit={rc}", flush=True)


if __name__ == "__main__":
    main()
