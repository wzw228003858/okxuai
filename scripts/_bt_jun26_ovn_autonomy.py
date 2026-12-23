#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Autonomous Jun26 direction overnight chain.

Runs packs in order until PASS (Jun>=400, Mar/Apr>=480) or exhausted.
Writes STATUS.md for when user returns. Compound only. No tight×flip unlock.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PY = sys.executable
SCRIPT = ROOT / "scripts" / "_bt_jun26_ovn_loop.py"
STATUS = FLOW / "F_flip05_sl10_jun26_ovn_AUTONOMY_STATUS.md"
SUMMARY = FLOW / "F_flip05_sl10_jun26_ovn_AUTONOMY_SUMMARY.json"

# Direction-first packs (jh1 skip-short already abandoned)
ROUNDS = [
    x.strip()
    for x in str(os.environ.get("BT_AUTO_ROUNDS") or "jdir,jdir2").split(",")
    if x.strip()
]
JUN_CUT = float(os.environ.get("BT_JUN_CUT") or 400)
MAR_CUT = float(os.environ.get("BT_MAR_CUT") or 480)
APR_CUT = float(os.environ.get("BT_APR_CUT") or 480)
WORKERS = str(os.environ.get("BT_WORKERS") or "8")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write_status(text: str) -> None:
    STATUS.write_text(text, encoding="utf-8")
    print(text, flush=True)


def _load_round(round_id: str) -> list[dict]:
    p = FLOW / f"F_flip05_sl10_jun26_ovn_{round_id}_s8_eq500_min100.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def _table(rows: list[dict]) -> dict[str, dict[str, float]]:
    by: dict[str, dict[str, float]] = {}
    for r in rows:
        if r.get("error"):
            continue
        by.setdefault(str(r["variant"]), {})[str(r["label"])] = float(
            r.get("equity_end") or 0
        )
    return by


def _pass_list(by: dict[str, dict[str, float]]) -> list[str]:
    out = []
    for v, eqs in by.items():
        if (
            eqs.get("jun26", 0) >= JUN_CUT
            and eqs.get("mar26", 0) >= MAR_CUT
            and eqs.get("apr26", 0) >= APR_CUT
        ):
            out.append(v)
    out.sort(key=lambda v: -by[v].get("jun26", 0))
    return out


def _fmt_table(by: dict[str, dict[str, float]]) -> str:
    lines = [
        f"{'variant':<28} {'jun26':>8} {'mar26':>8} {'apr26':>8}  gate",
    ]
    ranked = sorted(
        by.items(),
        key=lambda kv: (-kv[1].get("jun26", 0), -kv[1].get("mar26", 0)),
    )
    for v, eqs in ranked:
        j = eqs.get("jun26", 0)
        m = eqs.get("mar26", 0)
        a = eqs.get("apr26", 0)
        gates = []
        if j < JUN_CUT:
            gates.append("JUN_FAIL")
        if m < MAR_CUT:
            gates.append("MAR_FAIL")
        if a < APR_CUT:
            gates.append("APR_FAIL")
        g = ",".join(gates) if gates else "PASS"
        lines.append(f"{v:<28} {j:8.1f} {m:8.1f} {a:8.1f}  {g}")
    return "\n".join(lines)


def _best_jun(by: dict[str, dict[str, float]]) -> tuple[str, float]:
    if not by:
        return ("", 0.0)
    v = max(by.items(), key=lambda kv: kv[1].get("jun26", 0))
    return v[0], float(v[1].get("jun26", 0))


def _run(round_id: str, windows: str = "jun26,mar26,apr26", variants: str | None = None) -> int:
    env = os.environ.copy()
    env["BT_ROUND"] = round_id
    env["BT_WORKERS"] = WORKERS
    env["BT_SKIP_UNIVERSE_SYNC"] = "1"
    env["BT_WINDOWS"] = windows
    if variants:
        env["BT_VARIANTS"] = variants
    else:
        env.pop("BT_VARIANTS", None)
    print(
        f"\n===== AUTO RUN {round_id} wins={windows} variants={variants or 'pack'} =====",
        flush=True,
    )
    return subprocess.call([PY, "-u", str(SCRIPT)], cwd=str(ROOT), env=env)


def main() -> int:
    history: list[dict] = []
    best_overall = ("", 0.0, "")
    winners: list[str] = []
    win_round: str | None = None

    _write_status(
        f"# Jun26 autonomy\n\nstarted: {_now()}\n"
        f"rounds: {ROUNDS}\n"
        f"gate: Jun>={JUN_CUT} Mar>={MAR_CUT} Apr>={APR_CUT}\n"
        f"parity: compound eq*0.95/8, full USDT-SWAP, no tight×flip unlock\n"
        f"structural: major_flip_long fall-through if 0 fills → day_flow\n\n"
        f"status: running\n"
    )

    for rid in ROUNDS:
        # Skip if already complete and env says reuse
        existing = _load_round(rid)
        reuse = str(os.environ.get("BT_REUSE_EXISTING") or "").strip() == "1"
        if reuse and existing:
            print(f"reuse existing {rid}", flush=True)
            rc = 0
        else:
            rc = _run(rid)
        if rc != 0:
            _write_status(
                f"# Jun26 autonomy\n\nFAILED round={rid} rc={rc} at {_now()}\n"
            )
            return rc
        by = _table(_load_round(rid))
        passes = _pass_list(by)
        bj, beq = _best_jun(by)
        history.append(
            {
                "round": rid,
                "best": bj,
                "best_jun": beq,
                "passes": passes,
                "table": by,
            }
        )
        if beq > best_overall[1]:
            best_overall = (bj, beq, rid)
        body = (
            f"# Jun26 autonomy\n\nupdated: {_now()}\n"
            f"last_round: {rid}\n"
            f"best_so_far: {best_overall[0]} jun={best_overall[1]:.1f} ({best_overall[2]})\n"
            f"PASS this round: {passes or 'none'}\n\n"
            f"## {rid}\n\n```\n{_fmt_table(by)}\n```\n\n"
            f"history: {[h['round']+':'+h['best']+'/'+str(round(h['best_jun'],1)) for h in history]}\n"
        )
        _write_status(body)
        if passes:
            winners = passes
            win_round = rid
            break

    summary = {
        "updated": _now(),
        "winners": winners,
        "win_round": win_round,
        "best_overall": {
            "variant": best_overall[0],
            "jun": best_overall[1],
            "round": best_overall[2],
        },
        "history": [
            {
                "round": h["round"],
                "best": h["best"],
                "best_jun": h["best_jun"],
                "passes": h["passes"],
            }
            for h in history
        ],
        "gate": {"jun": JUN_CUT, "mar": MAR_CUT, "apr": APR_CUT},
    }

    if winners and win_round:
        # Full 6w regression on winners
        reg = f"{win_round}_all"
        rc = _run(reg, windows="all", variants=",".join(winners))
        summary["regression_rc"] = rc
        summary["regression_round"] = reg
        by_all = _table(_load_round(reg))
        summary["regression_table"] = by_all
        _write_status(
            f"# Jun26 autonomy\n\nDONE PASS at {_now()}\n"
            f"winners: {winners} from {win_round}\n"
            f"regression: {reg} rc={rc}\n\n"
            f"```\n{_fmt_table(by_all) if by_all else '(pending)'}\n```\n"
        )
    else:
        # If best jun improved but no PASS, queue jdir3 structural stretch if not done
        if "jdir3" not in ROUNDS and best_overall[1] < JUN_CUT:
            # one more stretch pack defined in loop — only if pack exists
            from importlib.util import spec_from_loader, module_from_spec
            # just try running jdir3 if PACKS has it
            env_check = os.environ.copy()
            env_check["BT_ROUND"] = "jdir3"
            # discover via running python
            code = (
                "import sys; sys.path.insert(0,'scripts'); "
                "import importlib.util; "
                "s=importlib.util.spec_from_file_location('m','scripts/_bt_jun26_ovn_loop.py'); "
                "print('jdir3' in __import__('runpy').run_path('scripts/_bt_jun26_ovn_loop.py').get('PACKS',{}))"
            )
            # simpler: check file text
            loop_src = (ROOT / "scripts" / "_bt_jun26_ovn_loop.py").read_text(encoding="utf-8")
            if '"jdir3"' in loop_src or "'jdir3'" in loop_src:
                rc = _run("jdir3")
                by = _table(_load_round("jdir3"))
                passes = _pass_list(by)
                bj, beq = _best_jun(by)
                history.append(
                    {"round": "jdir3", "best": bj, "best_jun": beq, "passes": passes, "table": by}
                )
                if beq > best_overall[1]:
                    best_overall = (bj, beq, "jdir3")
                summary["history"] = [
                    {
                        "round": h["round"],
                        "best": h["best"],
                        "best_jun": h["best_jun"],
                        "passes": h["passes"],
                    }
                    for h in history
                ]
                summary["best_overall"] = {
                    "variant": best_overall[0],
                    "jun": best_overall[1],
                    "round": best_overall[2],
                }
                if passes:
                    winners = passes
                    win_round = "jdir3"
                    summary["winners"] = winners
                    summary["win_round"] = win_round

        _write_status(
            f"# Jun26 autonomy\n\nDONE no PASS at {_now()}\n"
            f"best: {best_overall[0]} jun={best_overall[1]:.1f} ({best_overall[2]})\n"
            f"gate still Jun>={JUN_CUT}\n\n"
            + "\n\n".join(
                f"## {h['round']}\n\n```\n{_fmt_table(h.get('table') or {})}\n```"
                for h in history
            )
            + "\n"
        )

    SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("AUTONOMY DONE", summary.get("winners"), summary.get("best_overall"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
