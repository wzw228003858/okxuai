# -*- coding: utf-8 -*-
"""Sep26: head1 × {h1div, carry} 2x2 — isolate carry kill. Probe only."""
from __future__ import annotations

import csv
import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_head1_carry_kill_grid_sep26.json"

GRID = [
    ("A_bj01_c1_h0", True, False),   # carry on, h1div off = ledger head1
    ("A_bj01_c1_h1", True, True),    # carry + h1div
    ("A_bj01_c0_h0", False, False),  # no carry, no h1div
    ("A_bj01_c0_h1", False, True),   # no carry + h1div (=498)
]


def _last_eq(tag: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def _run(tag: str, carry: bool, h1div: bool) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": bool(h1div),
            "flat_bj_carry_1h": bool(carry),
            "flat_loss_bj_open": False,
            "keep_trades": True,
        }
    )
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass
    r = ovn._run_one((tag, "A", LAB, ov, "1m"))
    eq, dd, end = _last_eq(tag)
    return {
        "carry": carry,
        "h1div": h1div,
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "end": end,
        "n_skip_h1": int((r or {}).get("n_skip_bj01_h1_h0div") or 0),
        "error": (r or {}).get("error"),
    }


def main() -> None:
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    results = {}
    for tag, carry, h1div in GRID:
        print(f"=== {tag} carry={carry} h1div={h1div} ===", flush=True)
        row = _run(tag, carry, h1div)
        results[tag] = row
        print(row, flush=True)
    payload = {
        "note": "sep26 head1 2x2: flat_bj_carry_1h × h1div(extended)",
        "ref_ledger_head1": 245.8,
        "results": results,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    for tag, row in results.items():
        print(tag, row["eq"], flush=True)


if __name__ == "__main__":
    main()
