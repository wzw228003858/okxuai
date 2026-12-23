# -*- coding: utf-8 -*-
"""从 A_bj01_sm_slv06_bera 过夜 CSV 写 F_OLDPATH_BJ01_BERA_A_SEED.json 并 rebuild 台账。"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_bera"
SEED = FLOW / "F_OLDPATH_BJ01_BERA_A_SEED.json"
NOTE = "2026-10-26 bera_exit v5 full-window reanchor (user override paper n=3)"

MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]


def _last(lab: str) -> dict:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    if not p.exists():
        raise FileNotFoundError(p)
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty {p}")
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
        "note": NOTE,
        "complete": True,
    }


def main() -> None:
    blob = {lab: _last(lab) for lab in MONTHS}
    payload = {"a5g05_cs2_mfb10": {"bj01_bera": blob}}
    SEED.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    s = sum(c["eq"] for c in blob.values())
    print(f"SEED {SEED} sum={s:.1f}", flush=True)
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_d_stars_ledger.py")],
        cwd=str(ROOT),
        check=False,
    )
    if r.returncode != 0:
        raise SystemExit(r.returncode)
    print("rebuild ok", flush=True)


if __name__ == "__main__":
    main()
