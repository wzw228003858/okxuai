# -*- coding: utf-8 -*-
"""Build F_OLDPATH_BJ01_AAVE_A_SEED.json from aave overnight CSVs / probe."""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
OUT = FLOW / "F_OLDPATH_BJ01_AAVE_A_SEED.json"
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
NOTE = "2026-10-23 h60 peak0.2%+hold40 + aixbt_exit full-window reanchor"


def main() -> None:
    cool: dict[str, dict] = {}
    for lab in MONTHS:
        p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        last = None
        with p.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                last = row
        assert last, lab
        cool[lab] = {
            "eq": round(float(last["已实现权益"]), 1),
            "dd": round(float(last.get("累计最大回撤%") or 0), 2),
            "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
            "note": NOTE,
            "complete": True,
        }
    payload = {"a5g05_cs2_mfb10": {"bj01_aave": cool}}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    eqs = [cool[m]["eq"] for m in MONTHS]
    chain = 500.0
    for e in eqs:
        chain *= e / 500.0
    print(f"wrote {OUT.name} sum={sum(eqs):.1f} chain={chain:.1f} n={len(eqs)}")


if __name__ == "__main__":
    main()
