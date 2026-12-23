#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overnight: keep hunting precise1m last1y survivors with density.

Protocol (anti-overfit):
  - Objective: finish year eq>=200, maximize n_enter among survivors, then eq
  - Prefer structural/soft levers; no calendar thr grids
  - Path A: reopen density FROM known survivor r5_abs8 (one knob at a time)
  - Path B: soft levers on dense base (from lever ablation winners)
  - Stop: runs/bt_flows/_overnight_STOP or max_rounds

Usage:
  python -u scripts/_overnight_dense_survive_loop.py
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
STATUS = FLOW / "_overnight_dense_STATUS.md"
LOG = FLOW / "_overnight_dense_loop.log"
STOP = FLOW / "_overnight_STOP"
PY = sys.executable

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_EQ0", "500")
os.environ.setdefault("BT_MIN_EQ", "200")
os.environ.setdefault("BT_STOP_MAX_DD", "0")
os.environ.setdefault("BT_WORKERS", "4")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def status(md: str) -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    prev = STATUS.read_text(encoding="utf-8") if STATUS.exists() else "# Overnight dense survive\n"
    STATUS.write_text(prev + "\n" + md + "\n", encoding="utf-8")


def stopped() -> bool:
    return STOP.exists()


def run_script(rel: str, env_extra: dict | None = None, timeout_h: float = 8.0) -> int:
    if stopped():
        log("STOP present — skip run")
        return 0
    env = os.environ.copy()
    if env_extra:
        env.update({k: str(v) for k, v in env_extra.items()})
    log(f"RUN {rel} env={env_extra or {}}")
    try:
        p = subprocess.run(
            [PY, "-u", str(ROOT / rel)],
            cwd=str(ROOT),
            env=env,
            timeout=int(timeout_h * 3600),
        )
        log(f"EXIT {rel} code={p.returncode}")
        return int(p.returncode)
    except subprocess.TimeoutExpired:
        log(f"TIMEOUT {rel}")
        return 124


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"bad json {path}: {e}")
        return {}


def summarize_rows(tag: str, path: Path) -> list[dict]:
    data = load_json(path)
    rows = data.get("rows") or data.get("survivors") or []
    if not rows and data.get("best"):
        rows = [data["best"]]
    surv = [
        r
        for r in rows
        if (not r.get("stopped_min_eq"))
        and (not r.get("blew"))
        and float(r.get("equity_end") or 0) >= 200
    ]
    surv.sort(key=lambda r: (float(r.get("equity_end") or 0), int(r.get("n_enter") or 0)), reverse=True)
    lines = [f"## {tag}", f"file={path.name}", f"survivors={len(surv)}"]
    for r in (surv or sorted(rows, key=lambda x: float(x.get("equity_end") or 0), reverse=True))[:8]:
        lines.append(
            f"- {r.get('label')}: eq={r.get('equity_end')} ent={r.get('n_enter')} "
            f"sl%={r.get('sl_rate_pct')} stop={r.get('stopped_min_eq_day')} dd={r.get('dd')}"
        )
    status("\n".join(lines))
    return surv


def wait_lever_if_running() -> None:
    """If lever log exists and no json yet, wait up to 6h."""
    log_path = FLOW / "_F_sl10_dense_lever_precise1m_last1y.log"
    out = FLOW / "F_sl10_dense_lever_precise1m_eq500_last1y.json"
    if out.exists():
        log("lever json already present")
        return
    # Prefer finishing the in-flight python job; poll file
    deadline = time.time() + 6 * 3600
    log("waiting for lever sweep json…")
    while time.time() < deadline:
        if stopped():
            return
        if out.exists():
            log("lever json ready")
            return
        # also accept TXT as done marker if json race
        txt = FLOW / "F_sl10_dense_lever_precise1m_eq500_last1y.txt"
        if txt.exists() and "wrote" in txt.read_text(encoding="utf-8", errors="ignore"):
            time.sleep(5)
            if out.exists():
                return
        time.sleep(60)
    log("lever wait timed out — continuing")


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    if STOP.exists():
        # fresh night: clear stop only if user left it — respect stop
        log("STOP file present at start — exit (delete _overnight_STOP to run)")
        return 0

    log("=== overnight dense survive start ===")
    status(f"## start {time.strftime('%Y-%m-%d %H:%M:%S')}\nworkers={os.environ.get('BT_WORKERS')}")

    # 0) Finish / collect lever ablation
    wait_lever_if_running()
    if not (FLOW / "F_sl10_dense_lever_precise1m_eq500_last1y.json").exists():
        run_script("scripts/_bt_F_sl10_dense_lever_precise1m_last1y.py", timeout_h=10)
    lever_surv = summarize_rows("lever ablation", FLOW / "F_sl10_dense_lever_precise1m_eq500_last1y.json")

    if stopped():
        return 0

    # 1) Bridge density UP from known survivor r5_abs8 core (existing chase script)
    run_script("scripts/_bt_F_sl10_chase_precise1m_last1y.py", {"BT_MIN_EQ": "200"}, timeout_h=14)
    bridge_surv = summarize_rows(
        "chase from abs8", FLOW / "F_sl10_chase_precise1m_eq500_last1y.json"
    )

    if stopped():
        return 0

    # 2) Soft-stack on near-miss dense (if lever had long-lived / high-ent near misses)
    run_script("scripts/_bt_F_sl10_dense_softstack_precise1m_last1y.py", timeout_h=12)
    soft_surv = summarize_rows(
        "dense softstack", FLOW / "F_sl10_dense_softstack_precise1m_eq500_last1y.json"
    )

    if stopped():
        return 0

    # 3) If any survivors, try density+1 step from best survivor ov
    all_surv = lever_surv + bridge_surv + soft_surv
    if all_surv:
        best = max(all_surv, key=lambda r: (float(r.get("equity_end") or 0), int(r.get("n_enter") or 0)))
        status(f"## BEST SURVIVOR\n{json.dumps(best, ensure_ascii=False, indent=2)[:2000]}")
        # write candidates for one denser follow
        cands = {
            "candidates": [
                {
                    "label": f"follow_{best.get('label')}",
                    "ov": dict(best.get("ov") or {}),
                    "eq": best.get("equity_end"),
                }
            ]
        }
        # bump density one step if possible
        ov = dict(cands["candidates"][0]["ov"])
        if not ov.get("allow_mid_refill"):
            ov2 = dict(ov)
            ov2["allow_mid_refill"] = True
            cands["candidates"].append({"label": "follow_add_mid", "ov": ov2})
        if int(ov.get("max_slots") or 4) < 8:
            ov3 = dict(ov)
            ov3["max_slots"] = min(8, int(ov.get("max_slots") or 4) + 2)
            cands["candidates"].append({"label": "follow_slots_up", "ov": ov3})
        if float(ov.get("min_abs_ret") or 0.08) > 0.05:
            ov4 = dict(ov)
            ov4["min_abs_ret"] = max(0.05, float(ov.get("min_abs_ret") or 0.08) - 0.01)
            cands["candidates"].append({"label": "follow_abs_down", "ov": ov4})
        cp = FLOW / "_overnight_follow_candidates.json"
        cp.write_text(json.dumps(cands, ensure_ascii=False, indent=2), encoding="utf-8")
        run_script(
            "scripts/_bt_F_sl10_precise_follow_candidates.py",
            {
                "BT_CANDIDATES_JSON": str(cp),
                "BT_FOLLOW_OUT": str(FLOW / "F_sl10_overnight_follow_precise1m.json"),
                "BT_INTRA_CASCADE": "1m",
            },
            timeout_h=10,
        )
        summarize_rows("overnight follow", FLOW / "F_sl10_overnight_follow_precise1m.json")
    else:
        status("## no survivors yet — will rely on bridge/softstack outputs")

    log("=== overnight dense survive end ===")
    status(f"## end {time.strftime('%Y-%m-%d %H:%M:%S')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
