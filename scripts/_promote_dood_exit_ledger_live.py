# -*- coding: utf-8 -*-
"""Promote dood_exit: recommend D/A + seed sidecar for ledger rebuild."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PROBE = FLOW / "F_probe_bj01_dood_exit_jan25_sep26.json"
SEED = FLOW / "F_OLDPATH_BJ01_DOOD_A_SEED.json"
NOTE_D = (
    "；+dood_exit（空：软峰[1.8%,3)≤15m+mae≥3%+hold[10,40)+mae≥5% rc≤−3%）。"
    "2026-10-29 台账换锚 dood。需重启才生效。"
)
NOTE_A = NOTE_D


def _patch_recommend(path: Path, note_suffix: str) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))
    note = str(raw.get("note") or "")
    if "dood_exit" not in note:
        raw["note"] = note.rstrip() + note_suffix
    for key in ("stack", "live_cfg"):
        blob = raw.get(key)
        if isinstance(blob, dict):
            blob["dood_exit"] = True
    raw["dood_exit"] = True
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"patched {path}")


def _write_seed() -> None:
    probe = json.loads(PROBE.read_text(encoding="utf-8"))
    by = probe.get("by_lab") or {}
    cool: dict = {}
    for lab, row in by.items():
        if not isinstance(row, dict) or row.get("eq") is None:
            continue
        cool[lab] = {
            "eq": float(row["eq"]),
            "dd": float(row["dd"]) if row.get("dd") is not None else None,
            "src": [
                f"runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_{lab}_daily.csv"
            ],
            "note": (
                f"2026-10-29 dood_exit v3 full-window reanchor "
                f"n_dood={int(row.get('n_dood_exit') or 0)} "
                f"delta={float(row.get('delta') or 0):+.1f}"
            ),
            "complete": True,
        }
    payload = {"a5g05_cs2_mfb10": {"bj01_dood": cool}}
    SEED.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"seed {SEED} months={len(cool)} sum={sum(c['eq'] for c in cool.values()):.1f}")


def main() -> None:
    _patch_recommend(ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json", NOTE_D)
    _patch_recommend(ROOT / "runs" / "recommend_F_A_a5g05_cs2_mfb10.json", NOTE_A)
    _write_seed()


if __name__ == "__main__":
    main()
