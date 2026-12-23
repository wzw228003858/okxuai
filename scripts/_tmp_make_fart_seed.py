# -*- coding: utf-8 -*-
"""Build F_OLDPATH_BJ01_FART_A_SEED.json from full-window probe."""
import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
probe = json.loads((FLOW / "F_probe_bj01_fart_exit_jan25_sep26.json").read_text(encoding="utf-8"))
by = probe["by_lab"]
cool = {}
for lab, row in by.items():
    if "eq" not in row:
        continue
    cool[lab] = {
        "eq": float(row["eq"]),
        "dd": float(row["dd"]) if row.get("dd") is not None else None,
        "src": [f"runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_{lab}_daily.csv"],
        "note": "2026-10-24 fart_exit v7 full-window reanchor",
        "complete": True,
    }
out = {"a5g05_cs2_mfb10": {"bj01_fart": cool}}
path = FLOW / "F_OLDPATH_BJ01_FART_A_SEED.json"
path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("wrote", path, "n=", len(cool), "sum=", round(sum(c["eq"] for c in cool.values()), 1))
