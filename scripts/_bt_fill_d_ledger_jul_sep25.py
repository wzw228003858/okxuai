# -*- coding: utf-8 -*-
"""Fill D ledger jul25–sep25 for living sm08L + nocarry. Recommend untouched.

jobs=6 workers=6. After run: merge sidecar seeds + rebuild F_D_STARS_LEDGER.
"""
from __future__ import annotations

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
OUT = FLOW / "F_probe_bj01_sm08L_nocarry_jul_sep25.json"
MAX_WORKERS = 6
MONTHS = ["jul25", "aug25", "sep25"]
MONTH_END = {
    "jul25": "2025-07-31",
    "aug25": "2025-08-31",
    "sep25": "2025-09-30",
}

# tag, extra overlay on FULL
KNIVES = [
    ("sm08L", "A_bj01_sm_sm08L", {}),
    ("nocarry", "A_bj01_abl_nocarry", {"flat_bj_carry_1h": False}),
]


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(extra)
    return ov


def _csv_complete(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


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
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
    }


def _patch_seed(cool: str, seed_name: str, tag: str) -> None:
    path = FLOW / seed_name
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    star = next((k for k in raw if not str(k).startswith("_")), "a5g05_cs2_mfb10")
    blob = raw.setdefault(star, {})
    months = blob.setdefault(cool, {})
    for lab in MONTHS:
        cell = _last_eq(tag, lab)
        months[lab] = {
            "eq": cell["eq"],
            "dd": cell["dd"],
            "src": cell["src"],
            "note": "2026-10-06 台账补 25年7–9 月",
            "complete": True,
            "early_stop": False,
            "end": cell["end"],
        }
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"patched {path.name}", flush=True)


def main() -> None:
    jobs = []
    by: dict[str, dict] = {n: {} for n, _, _ in KNIVES}
    tags = {n: t for n, t, _ in KNIVES}
    extras = {n: e for n, _, e in KNIVES}
    for name, tag, extra in KNIVES:
        for lab in MONTHS:
            if _csv_complete(tag, lab):
                by[name][lab] = {**_last_eq(tag, lab), "resumed": True}
                print(f"  skip done {name}/{lab} eq={by[name][lab]['eq']}", flush=True)
                continue
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = max(1, min(MAX_WORKERS, len(jobs) or 1))
    keep_ms = ovn._ms(ovn._win("jul25")[1])
    last_ms = ovn._ms(ovn._win("sep25")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    if jobs:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                tag, _b, lab, _ovk, _p = futs[fut]
                name = next(n for n, t, _ in KNIVES if t == tag)
                try:
                    r = fut.result()
                    row = {
                        **_last_eq(tag, lab),
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                    }
                    by[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']}",
                        flush=True,
                    )
                except Exception as e:
                    by[name][lab] = {"error": str(e)}
                    print(f"  FAIL {name}/{lab}: {e}", flush=True)

    payload = {"note": "D ledger fill jul25–sep25 sm08L+nocarry", "months": MONTHS, "knives": by}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)

    ok = all(
        (by.get(n) or {}).get(lab, {}).get("eq") is not None
        for n, _, _ in KNIVES
        for lab in MONTHS
    )
    if not ok:
        print("incomplete — skip seed/rebuild", flush=True)
        return
    _patch_seed("bj01_sm08L", "F_OLDPATH_BJ01_SM08L_A_SEED.json", tags["sm08L"])
    _patch_seed("bj01_nocarry", "F_OLDPATH_BJ01_NOCARRY_A_SEED.json", tags["nocarry"])
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_d_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print(f"rebuild exit={rc}", flush=True)


if __name__ == "__main__":
    main()
