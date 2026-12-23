#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Chain jun26 overnight rounds until PASS or packs exhausted."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PY = sys.executable
SCRIPT = ROOT / "scripts" / "_bt_jun26_ovn_loop.py"
ROUNDS = ["j1", "j2", "j3"]
JUN_CUT = float(os.environ.get("BT_JUN_CUT") or 400)
MAR_CUT = float(os.environ.get("BT_MAR_CUT") or 480)
APR_CUT = float(os.environ.get("BT_APR_CUT") or 480)


def _pass_variants(round_id: str) -> list[str]:
    p = FLOW / f"F_flip05_sl10_jun26_ovn_{round_id}_s8_eq500_min100.json"
    if not p.exists():
        return []
    rows = json.loads(p.read_text(encoding="utf-8"))
    by: dict[str, dict[str, float]] = {}
    for r in rows:
        by.setdefault(str(r["variant"]), {})[str(r["label"])] = float(
            r.get("equity_end") or 0
        )
    out = []
    for v, eqs in by.items():
        if (
            eqs.get("jun26", 0) >= JUN_CUT
            and eqs.get("mar26", 0) >= MAR_CUT
            and eqs.get("apr26", 0) >= APR_CUT
        ):
            out.append(v)
    # prefer higher jun
    out.sort(key=lambda v: -by[v].get("jun26", 0))
    return out


def _run(round_id: str, windows: str | None = None, variants: str | None = None) -> int:
    env = os.environ.copy()
    env["BT_ROUND"] = round_id
    env["BT_WORKERS"] = env.get("BT_WORKERS") or "8"
    env["BT_SKIP_UNIVERSE_SYNC"] = "1"
    if windows:
        env["BT_WINDOWS"] = windows
    else:
        env.pop("BT_WINDOWS", None)
    if variants:
        env["BT_VARIANTS"] = variants
    else:
        env.pop("BT_VARIANTS", None)
    print(
        f"\n===== CHAIN RUN round={round_id} windows={windows or 'jun,mar,apr'} "
        f"variants={variants or 'pack'} =====",
        flush=True,
    )
    return subprocess.call([PY, "-u", str(SCRIPT)], cwd=str(ROOT), env=env)


def main() -> int:
    winners: list[str] = []
    win_round: str | None = None
    for rid in ROUNDS:
        rc = _run(rid)
        if rc != 0:
            print(f"round {rid} failed rc={rc}", flush=True)
            return rc
        winners = _pass_variants(rid)
        print(f"round {rid} PASS={winners}", flush=True)
        if winners:
            win_round = rid
            break
    summary = {
        "winners": winners,
        "win_round": win_round,
        "jun_cut": JUN_CUT,
        "mar_cut": MAR_CUT,
        "apr_cut": APR_CUT,
    }
    if not winners or not win_round:
        print("NO PASS after j1-j3", flush=True)
        (FLOW / "F_flip05_sl10_jun26_ovn_CHAIN_SUMMARY.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return 0
    # full regression on winners (separate tag so pack json not overwritten)
    rc = _run(f"{win_round}_all", windows="all", variants=",".join(winners))
    summary["regression_rc"] = rc
    summary["regression_round"] = f"{win_round}_all"
    (FLOW / "F_flip05_sl10_jun26_ovn_CHAIN_SUMMARY.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("CHAIN DONE", summary, flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
