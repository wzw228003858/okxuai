#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Register A/C livebug_short backup stars with measured months into ledgers."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"

A_STAR = "a5g05_cs2_mfb10_livebug_short"
C_STAR = "t03_a7g15_livebug_short"

A_CELLS = {
    "may24": {
        "eq": 207.2,
        "dd": 67.0,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100_A_live_bug_short_may24_daily.csv",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.txt",
        ],
    },
    "jan25": {
        "eq": 1470.1,
        "dd": 36.3,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100_A_live_bug_short_jan25_daily.csv",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.txt",
        ],
    },
}

C_CELLS = {
    "jan25": {
        "eq": 472.7,
        "dd": 41.5,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100_C_live_bug_short_jan25_daily.csv",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.txt",
        ],
    },
    # may24 probe C=98.3 contaminated (same run C_ok=98 vs ledger 151.6) — omit
}

NOTE = (
    "BACKUP：主星栈 + force_entry_short=True（修前 anytime 硬编码 short）。"
    "非实盘主推；recommend live=false。jan25 long=0 → bug 空操作；"
    "A may24≈主星；C may24 探针污染未填。"
)


def _patch_a() -> None:
    jp = FLOW / "F_STARS_LEDGER.json"
    d = json.loads(jp.read_text(encoding="utf-8"))
    d["backup_stars"] = [A_STAR]
    d.setdefault("backup_data", {})
    d["backup_data"][A_STAR] = {"": A_CELLS}
    d["backup_note"] = NOTE
    d["backup_recommend"] = {
        A_STAR: "runs/recommend_F_A_a5g05_cs2_mfb10_livebug_short.json"
    }
    jp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("patched A ledger JSON (run scripts/_rebuild_stars_ledger.py for MD)")


def _patch_c() -> None:
    jp = FLOW / "F_C_STARS_LEDGER.json"
    d = json.loads(jp.read_text(encoding="utf-8"))
    d["backup_stars"] = [C_STAR]
    d.setdefault("backup_data", {})
    d["backup_data"][C_STAR] = C_CELLS
    d["backup_note"] = NOTE
    d["backup_recommend"] = {
        C_STAR: "runs/recommend_F_C_t03_a7g15_livebug_short.json"
    }
    jp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("patched C ledger JSON (run scripts/_rebuild_c_stars_ledger.py for MD)")


def main() -> int:
    _patch_a()
    _patch_c()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
