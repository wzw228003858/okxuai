#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ingest livebug_short fill JSON → A/C ledger SEED + rebuild MD."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
FLOW = ROOT / "runs" / "bt_flows"

A_STAR = "a5g05_cs2_mfb10_livebug_short"
C_STAR = "t03_a7g15_livebug_short"
VTAG_A = "A_live_bug_short"
VTAG_C = "C_live_bug_short"

# Prior one-off runs (kept if fill JSON lacks them)
PRIOR = {
    (VTAG_A, "may24"): {
        "eq": 207.2,
        "dd": 67.0,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.txt",
        ],
    },
    (VTAG_A, "jan25"): {
        "eq": 1470.1,
        "dd": 36.3,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.txt",
        ],
    },
    (VTAG_C, "jan25"): {
        "eq": 472.7,
        "dd": 41.5,
        "src": [
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.json",
            "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.txt",
        ],
    },
}


def _dd_from_daily(path: Path) -> float | None:
    if not path.exists():
        return None
    eqs: list[float] = []
    with path.open(encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            for k in ("equity", "eq", "equity_end"):
                if k in row and row[k] not in (None, ""):
                    try:
                        eqs.append(float(row[k]))
                    except Exception:
                        pass
                    break
    if not eqs:
        return None
    peak = eqs[0]
    max_dd = 0.0
    for e in eqs:
        if e > peak:
            peak = e
        if peak > 0:
            max_dd = max(max_dd, (peak - e) / peak * 100.0)
    return round(max_dd, 1)


def _find_fill() -> Path | None:
    cands = sorted(
        FLOW.glob("F_flip05_sl10_live_bug_short_fill*_s8_eq500_min100.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return cands[0] if cands else None


def _cells_from_rows(rows: list[dict]) -> dict[str, dict[str, dict]]:
    """variant → month → cell."""
    out: dict[str, dict[str, dict]] = {VTAG_A: {}, VTAG_C: {}}
    for r in rows:
        if not isinstance(r, dict) or r.get("error"):
            continue
        if r.get("skipped_known"):
            continue
        v = str(r.get("variant") or "")
        lab = str(r.get("label") or "")
        if v not in out or not lab:
            continue
        eq = float(r.get("equity_end") or 0)
        if eq <= 0:
            continue
        daily = Path(str(r.get("daily_path") or ""))
        dd = r.get("max_dd")
        if dd is None and daily:
            dd = _dd_from_daily(daily)
        srcs = []
        fill = _find_fill()
        if fill:
            srcs.append(f"runs/bt_flows/{fill.name}")
        if daily and daily.exists():
            try:
                srcs.append(str(daily.relative_to(ROOT)).replace("\\", "/"))
            except Exception:
                srcs.append(str(daily).replace("\\", "/"))
        cell: dict = {"eq": round(eq, 1), "src": srcs}
        if dd is not None:
            cell["dd"] = float(dd)
        out[v][lab] = cell
    # merge PRIOR if missing
    for (v, lab), cell in PRIOR.items():
        out.setdefault(v, {})
        if lab not in out[v]:
            out[v][lab] = dict(cell)
    return out


def main() -> int:
    fill = _find_fill()
    rows: list[dict] = []
    if fill:
        raw = json.loads(fill.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else []
        print(f"ingest {fill.name} n={len(rows)}")
    else:
        print("no fill JSON — using PRIOR only")
    by = _cells_from_rows(rows)

    # --- patch A rebuild SEED ---
    a_py = ROOT / "scripts" / "_rebuild_stars_ledger.py"
    # Write sidecar SEED JSON consumed by rebuild if present
    seed_a = FLOW / "F_BACKUP_LIVEBUG_A_SEED.json"
    seed_c = FLOW / "F_BACKUP_LIVEBUG_C_SEED.json"
    a_months = by.get(VTAG_A) or {}
    c_months = by.get(VTAG_C) or {}
    seed_a.write_text(
        json.dumps({A_STAR: {"": a_months}}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    seed_c.write_text(
        json.dumps({C_STAR: c_months}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"A months={sorted(a_months)} n={len(a_months)}")
    print(f"C months={sorted(c_months)} n={len(c_months)}")

    # Patch ledger JSON backup_data directly then rebuild
    a_led = FLOW / "F_STARS_LEDGER.json"
    c_led = FLOW / "F_C_STARS_LEDGER.json"
    if a_led.exists():
        d = json.loads(a_led.read_text(encoding="utf-8"))
        d["backup_stars"] = [A_STAR]
        d["backup_data"] = {A_STAR: {"": a_months}}
        a_led.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("patched F_STARS_LEDGER.json backup_data")
    if c_led.exists():
        d = json.loads(c_led.read_text(encoding="utf-8"))
        d["backup_stars"] = [C_STAR]
        d["backup_data"] = {C_STAR: c_months}
        c_led.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("patched F_C_STARS_LEDGER.json backup_data")

    # Update rebuild script SEED for A (livebug block) via sidecar load if we add it;
    # for now also dump months for manual — prefer editing SEED in rebuild.
    print("next: python scripts/_rebuild_stars_ledger.py && python scripts/_rebuild_c_stars_ledger.py")
    print("(rebuild scripts must load sidecar SEED — patching now)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
