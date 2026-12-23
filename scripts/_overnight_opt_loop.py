#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overnight orchestrator: run coarse digs, then precise on survivors.

Usage:
  python -u scripts/_overnight_opt_loop.py

Stops when: survivor found + precise done, or max_rounds, or STOP file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
STATUS = FLOW / "_overnight_opt_STATUS.md"
STOP = FLOW / "_overnight_STOP"
PY = sys.executable

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_EQ0", "500")
os.environ.setdefault("BT_MIN_EQ", "200")
os.environ.setdefault("BT_STOP_MAX_DD", "0")
os.environ.setdefault("BT_WORKERS", "10")


def log(msg: str) -> None:
    line = time.strftime("%H:%M:%S") + " " + msg
    print(line, flush=True)
    with (FLOW / "_overnight_opt_loop.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_script(rel: str, env_extra: dict | None = None) -> int:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    log(f"RUN {rel}")
    p = subprocess.run(
        [PY, "-u", str(ROOT / rel)],
        cwd=str(ROOT),
        env=env,
    )
    log(f"EXIT {rel} code={p.returncode}")
    return int(p.returncode)


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def append_status(text: str) -> None:
    prev = STATUS.read_text(encoding="utf-8") if STATUS.exists() else ""
    STATUS.write_text(prev + "\n" + text + "\n", encoding="utf-8")


def run_precise_candidates(cands_path: Path, tag: str) -> Path | None:
    """Run precise1m on candidate ovs; write results."""
    data = load_json(cands_path)
    cands = data.get("candidates") or []
    if not cands:
        return None
    # Write a tiny precise runner inline via env BT_ONLY-style custom script call
    script = ROOT / "scripts" / "_bt_F_sl10_precise_follow_candidates.py"
    if not script.exists():
        log("missing precise follow script")
        return None
    out = FLOW / f"{tag}_precise_follow.json"
    env = {
        "BT_COARSE": "0",
        "BT_INTRA_CASCADE": "1m",
        "BT_CANDIDATES_JSON": str(cands_path),
        "BT_FOLLOW_OUT": str(out),
        "BT_WORKERS": os.environ.get("BT_WORKERS", "4"),
    }
    rc = run_script("scripts/_bt_F_sl10_precise_follow_candidates.py", env)
    return out if rc == 0 and out.exists() else None


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    log("=== overnight loop start ===")

    # Phase 1: R5 coarse
    if STOP.exists():
        log("STOP file present, exit")
        return 0
    run_script("scripts/_bt_F_sl10_r5_coarse_dig_last1y.py", {"BT_COARSE": "1"})
    r5 = load_json(FLOW / "F_sl10_r5_coarse_eq500_last1y.json")
    surv = r5.get("survivors") or []
    append_status(f"## R5\nsurvivors={len(surv)} labels={[x.get('label') for x in surv]}\nbest={ (r5.get('best') or {}).get('label') } stop={(r5.get('best') or {}).get('stopped_min_eq_day')}")

    cands = FLOW / "F_sl10_r5_coarse_eq500_last1y_precise_candidates.json"
    if surv:
        log(f"R5 survivors={len(surv)} → precise follow")
        run_precise_candidates(cands, "F_sl10_r5")
        append_status("## Precise follow after R5\nsee F_sl10_r5_*_precise_follow.json")
        log("done with survivors")
        return 0

    # Phase 2: R6 ultra-defensive coarse (generated script already may exist; else run r5 ultra focus)
    if STOP.exists():
        return 0
    log("no R5 survivors → R6 lever/slots dig")
    # Reuse r5 script with BT_ONLY on ultra packs if present, else write quick r6
    r6 = ROOT / "scripts" / "_bt_F_sl10_r6_coarse_dig_last1y.py"
    if r6.exists():
        run_script("scripts/_bt_F_sl10_r6_coarse_dig_last1y.py", {"BT_COARSE": "1"})
        r6j = load_json(FLOW / "F_sl10_r6_coarse_eq500_last1y.json")
        surv6 = r6j.get("survivors") or []
        append_status(f"## R6\nsurvivors={len(surv6)} best={(r6j.get('best') or {}).get('label')}")
        if surv6:
            run_precise_candidates(
                FLOW / "F_sl10_r6_coarse_eq500_last1y_precise_candidates.json",
                "F_sl10_r6",
            )
            return 0

    # Phase 3: precise smoke on longest-lived coarse even if dead (truth check)
    if STOP.exists():
        return 0
    log("precise smoke on top longevity candidates (even if coarse-dead)")
    run_precise_candidates(cands, "F_sl10_r5_smoke")
    append_status("## Precise smoke on near-misses\nsee follow json")
    log("=== overnight loop end ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
