# -*- coding: utf-8 -*-
"""Write nof30 probe cells into D sm08L sidecar + rebuild ledger."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PROBE = FLOW / "F_probe_bj01_sm08L_nof30_oct25_sep26.json"
SEED = FLOW / "F_OLDPATH_BJ01_SM08L_A_SEED.json"


def main() -> None:
    d = json.loads(PROBE.read_text(encoding="utf-8"))
    months_l = d["months"]
    note = d["note"]
    by = d["nof30"]
    raw = json.loads(SEED.read_text(encoding="utf-8"))
    star = next(k for k in raw if not str(k).startswith("_"))
    months: dict = {}
    for lab in months_l:
        c = by[lab]
        if c.get("eq") is None:
            raise SystemExit(f"missing eq {lab}")
        months[lab] = {
            "eq": c["eq"],
            "dd": c["dd"],
            "src": c["src"],
            "note": note,
            "complete": True,
            "early_stop": False,
            "end": c["end"],
        }
    raw[star]["bj01_sm08L"] = months
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"patched {SEED.name} sum {d['sum_old']}->{d['sum_new']} Δ={d['sum_delta']:+}", flush=True)
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_d_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print(f"rebuild exit={rc}", flush=True)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
