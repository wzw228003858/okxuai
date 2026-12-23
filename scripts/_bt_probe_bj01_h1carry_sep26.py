# -*- coding: utf-8 -*-
"""Sep26 only: head1 vs head1+h1div(carry/sl/div during H0). Probe only."""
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
OUT = FLOW / "F_probe_bj01_head1_h1carry_sep26.json"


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


def _run(tag: str, h1div: bool) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": bool(h1div),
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
    skip = int((r or {}).get("n_skip_bj01_h1_h0div") or 0)
    return {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "end": end,
        "n_skip_h1": skip,
        "equity_end": (r or {}).get("equity_end"),
        "error": (r or {}).get("error"),
    }


def main() -> None:
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    print("=== sep26 head1 baseline (no h1div) ===", flush=True)
    base = _run("A_bj01_head1_sep_base", False)
    print("base", base, flush=True)
    print("=== sep26 head1 + h1div(carry/sl/div@H0) ===", flush=True)
    knife = _run("A_bj01_head1_h1carry", True)
    print("knife", knife, flush=True)
    # Sep16 focus from trades
    tp = FLOW / "F_trades_A_bj01_head1_h1carry_sep26.json"
    trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
    d16 = [t for t in trades if str(t.get("day") or "") == "2026-09-16"]
    print("\n=== 2026-09-16 trades under knife ===", flush=True)
    for t in d16:
        print(
            t.get("entry_bj"),
            "->",
            t.get("exit_bj"),
            t.get("inst"),
            t.get("side"),
            t.get("reason"),
            "pnl",
            round(float(t.get("pnl") or 0), 1),
            flush=True,
        )
    payload = {
        "note": "sep26 only; h1div extended: H0 long div/carry/sl before 01:00 → skip H1",
        "base_head1": base,
        "head1_h1carry": knife,
        "delta_eq": round(knife["eq"] - base["eq"], 1),
        "ref_ledger_head1": 245.8,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\nDELTA", payload["delta_eq"], "wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
