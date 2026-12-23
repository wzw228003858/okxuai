#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ingest A/C sidefix fill → baseline old/new slash + backup fill sidecars + rebuild.

Reads:
  runs/bt_flows/F_flip05_sl10_sidefix_fill_all_s8_eq500_min100.json
  (+ jan24 probe if fill incomplete)

Writes:
  F_SIDEFIX_BASELINE_A_SEED.json  — a5g05_cs2_mfb10 with eq_legacy/eq
  F_SIDEFIX_BASELINE_C_SEED.json  — t03_a7g15 with eq_legacy/eq
  F_BACKUP_LIVEBUG_A_SEED.json / F_BACKUP_LIVEBUG_C_SEED.json

Then rebuilds A/C ledgers.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
FLOW = ROOT / "runs" / "bt_flows"

BASE_A = "a5g05_cs2_mfb10"
BASE_C = "t03_a7g15"
BUG_A = "a5g05_cs2_mfb10_livebug_short"
BUG_C = "t03_a7g15_livebug_short"

FILL_PATHS = [
    FLOW / "F_flip05_sl10_sidefix_fill_all_s8_eq500_min100.json",
    FLOW / "F_flip05_sl10_jan24_base_backup_sidefix_s8_eq500_min100.json",
]


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(p).replace("\\", "/")


def _load_rows() -> list[dict]:
    by: dict[str, dict] = {}
    for path in FILL_PATHS:
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows = raw if isinstance(raw, list) else (raw.get("results") or [])
        for r in rows:
            if not isinstance(r, dict) or r.get("error"):
                continue
            if r.get("equity_end") is None:
                continue
            k = str(r.get("key") or f"{r.get('variant')}/{r.get('label')}")
            if k:
                by[k] = r
    return list(by.values())


def _old_eq_map() -> dict[str, dict[str, dict]]:
    """star → month → {eq, dd} from current ledgers (pre-sidefix)."""
    out: dict[str, dict[str, dict]] = {BASE_A: {}, BASE_C: {}}
    # Prefer frozen snapshot written at fill start
    snap = FLOW / "F_SIDEFIX_LEGACY_SNAPSHOT.json"
    if snap.exists():
        try:
            raw = json.loads(snap.read_text(encoding="utf-8"))
            for star in (BASE_A, BASE_C):
                for m, cell in (raw.get(star) or {}).items():
                    if isinstance(cell, dict) and cell.get("eq") is not None:
                        out[star][m] = {
                            "eq": float(cell["eq"]),
                            "dd": cell.get("dd"),
                        }
            if out[BASE_A] or out[BASE_C]:
                return out
        except Exception:
            pass

    a_led = FLOW / "F_STARS_LEDGER.json"
    if a_led.exists():
        d = json.loads(a_led.read_text(encoding="utf-8"))
        living = d.get("data") or d.get("living") or {}
        row = (living.get(BASE_A) or {}).get("") or {}
        if isinstance(row, dict):
            for m, cell in row.items():
                if isinstance(cell, dict) and cell.get("eq") is not None:
                    out[BASE_A][m] = {"eq": float(cell["eq"]), "dd": cell.get("dd")}

    c_led = FLOW / "F_C_STARS_LEDGER.json"
    if c_led.exists():
        d = json.loads(c_led.read_text(encoding="utf-8"))
        matrix = d.get("matrix") or []
        if isinstance(matrix, list):
            for row in matrix:
                if not isinstance(row, dict):
                    continue
                if str(row.get("star") or "") != BASE_C:
                    continue
                months = row.get("months") or {}
                for m, cell in months.items():
                    if isinstance(cell, dict) and cell.get("eq") is not None:
                        out[BASE_C][m] = {
                            "eq": float(cell["eq"]),
                            "dd": cell.get("dd"),
                        }
    return out


def write_legacy_snapshot() -> Path:
    """Freeze current baseline eqs before sidefix overwrite (call once at fill start)."""
    snap = FLOW / "F_SIDEFIX_LEGACY_SNAPSHOT.json"
    if snap.exists():
        return snap
    # Temporarily ignore snap in _old_eq_map by reading ledgers directly
    out: dict[str, dict[str, dict]] = {BASE_A: {}, BASE_C: {}}
    a_led = FLOW / "F_STARS_LEDGER.json"
    if a_led.exists():
        d = json.loads(a_led.read_text(encoding="utf-8"))
        living = d.get("data") or {}
        row = (living.get(BASE_A) or {}).get("") or {}
        for m, cell in row.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                out[BASE_A][m] = {"eq": float(cell["eq"]), "dd": cell.get("dd")}
    c_led = FLOW / "F_C_STARS_LEDGER.json"
    if c_led.exists():
        d = json.loads(c_led.read_text(encoding="utf-8"))
        for row in d.get("matrix") or []:
            if not isinstance(row, dict) or str(row.get("star") or "") != BASE_C:
                continue
            for m, cell in (row.get("months") or {}).items():
                if isinstance(cell, dict) and cell.get("eq") is not None:
                    out[BASE_C][m] = {"eq": float(cell["eq"]), "dd": cell.get("dd")}
    snap.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote legacy snapshot A={len(out[BASE_A])} C={len(out[BASE_C])} → {snap.name}")
    return snap


def _legacy_from_sidecar() -> dict[str, dict[str, dict]]:
    """If baseline sidecar already has eq_legacy, keep first legacy (don't nest)."""
    out: dict[str, dict[str, dict]] = {BASE_A: {}, BASE_C: {}}
    for path, star, nest in (
        (FLOW / "F_SIDEFIX_BASELINE_A_SEED.json", BASE_A, True),
        (FLOW / "F_SIDEFIX_BASELINE_C_SEED.json", BASE_C, False),
    ):
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        months = ((raw.get(star) or {}).get("") or {}) if nest else (raw.get(star) or {})
        for m, cell in months.items():
            if not isinstance(cell, dict):
                continue
            leg = cell.get("eq_legacy")
            if leg is None:
                leg = cell.get("eq")
            if leg is None:
                continue
            out[star][m] = {"eq": float(leg), "dd": cell.get("dd_legacy")}
    return out


def _cell_from_row(r: dict, fill_src: str, old: dict | None) -> dict:
    eq = round(float(r["equity_end"]), 1)
    srcs = [fill_src]
    daily = r.get("daily_path")
    if daily:
        try:
            srcs.append(_rel(Path(str(daily))))
        except Exception:
            srcs.append(str(daily).replace("\\", "/"))
    cell: dict = {"eq": eq, "src": srcs}
    dd = r.get("max_dd")
    if dd is not None:
        cell["dd"] = float(dd)
    if old and old.get("eq") is not None:
        cell["eq_legacy"] = round(float(old["eq"]), 1)
        if old.get("dd") is not None:
            cell["dd_legacy"] = float(old["dd"])
    return cell


def main() -> int:
    write_legacy_snapshot()
    rows = _load_rows()
    print(f"rows={len(rows)}")
    old = _old_eq_map()
    # Prefer ledger/snapshot old; if re-ingest, keep first eq_legacy from existing sidecar
    prior_leg = _legacy_from_sidecar()
    for star in (BASE_A, BASE_C):
        for m, leg in prior_leg.get(star, {}).items():
            # Pin original legacy if sidecar already has it
            if prior_leg[star].get(m) and prior_leg[star][m].get("eq") is not None:
                old[star][m] = prior_leg[star][m]

    base_a: dict[str, dict] = {}
    base_c: dict[str, dict] = {}
    bug_a: dict[str, dict] = {}
    bug_c: dict[str, dict] = {}

    # merge existing backup sidecars
    for path, dest, nest in (
        (FLOW / "F_BACKUP_LIVEBUG_A_SEED.json", bug_a, True),
        (FLOW / "F_BACKUP_LIVEBUG_C_SEED.json", bug_c, False),
    ):
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        star = BUG_A if dest is bug_a else BUG_C
        months = ((raw.get(star) or {}).get("") or {}) if nest else (raw.get(star) or {})
        for m, cell in months.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                dest[m] = dict(cell)

    fill_src = _rel(FILL_PATHS[0]) if FILL_PATHS[0].exists() else _rel(FILL_PATHS[1])
    for r in rows:
        v = str(r.get("variant") or "")
        lab = str(r.get("label") or "")
        if not v or not lab:
            continue
        if v == BASE_A:
            base_a[lab] = _cell_from_row(r, fill_src, old.get(BASE_A, {}).get(lab))
        elif v == BASE_C:
            base_c[lab] = _cell_from_row(r, fill_src, old.get(BASE_C, {}).get(lab))
        elif v == BUG_A:
            # backup: overwrite/fill plain eq (no slash)
            cell = _cell_from_row(r, fill_src, None)
            cell.pop("eq_legacy", None)
            cell.pop("dd_legacy", None)
            bug_a[lab] = cell
        elif v == BUG_C:
            cell = _cell_from_row(r, fill_src, None)
            cell.pop("eq_legacy", None)
            cell.pop("dd_legacy", None)
            bug_c[lab] = cell

    (FLOW / "F_SIDEFIX_BASELINE_A_SEED.json").write_text(
        json.dumps({BASE_A: {"": base_a}}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (FLOW / "F_SIDEFIX_BASELINE_C_SEED.json").write_text(
        json.dumps({BASE_C: base_c}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (FLOW / "F_BACKUP_LIVEBUG_A_SEED.json").write_text(
        json.dumps({BUG_A: {"": bug_a}}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (FLOW / "F_BACKUP_LIVEBUG_C_SEED.json").write_text(
        json.dumps({BUG_C: bug_c}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"baseline A months={sorted(base_a)} n={len(base_a)}")
    print(f"baseline C months={sorted(base_c)} n={len(base_c)}")
    print(f"backup A months={sorted(bug_a)} n={len(bug_a)}")
    print(f"backup C months={sorted(bug_c)} n={len(bug_c)}")

    for script in (
        "scripts/_rebuild_stars_ledger.py",
        "scripts/_rebuild_c_stars_ledger.py",
    ):
        print(f"run {script}")
        subprocess.check_call([sys.executable, script], cwd=str(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
