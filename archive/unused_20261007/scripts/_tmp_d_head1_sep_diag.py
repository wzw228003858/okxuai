# -*- coding: utf-8 -*-
"""Sep26 head1 baseline blotter (keep_trades). Probe only."""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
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
TAG = "A_bj01_head1_sepdiag"
LAB = "sep26"


def main() -> None:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": False,
            "keep_trades": True,
        }
    )
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    r = ovn._run_one((TAG, "A", LAB, ov, "1m"))
    print("DONE eq", r.get("equity_end"), "err", r.get("error"), flush=True)
    tp = FLOW / f"F_trades_{TAG}_{LAB}.json"
    trades = json.loads(tp.read_text(encoding="utf-8"))
    by_rs = defaultdict(lambda: {"n": 0, "pnl": 0.0, "long": 0, "short": 0})
    by_day = defaultdict(lambda: {"n": 0, "pnl": 0.0, "reasons": defaultdict(float)})
    for t in trades:
        reason = str(t.get("reason") or "")
        side = str(t.get("side") or "")
        pnl = float(t.get("pnl") or 0)
        day = str(t.get("day") or "")
        b = by_rs[f"{reason}|{side}"]
        b["n"] += 1
        b["pnl"] += pnl
        if side == "long":
            b["long"] += 1
        else:
            b["short"] += 1
        d = by_day[day]
        d["n"] += 1
        d["pnl"] += pnl
        d["reasons"][reason] += pnl
    print("\n=== reason|side ===", flush=True)
    for k, v in sorted(by_rs.items(), key=lambda x: x[1]["pnl"]):
        print(
            f"{k:28} n={v['n']:3d} pnl={v['pnl']:+8.1f}",
            flush=True,
        )
    print("\n=== worst days ===", flush=True)
    for day, v in sorted(by_day.items(), key=lambda x: x[1]["pnl"])[:12]:
        rs = ", ".join(f"{a}={b:+.1f}" for a, b in sorted(v["reasons"].items(), key=lambda x: x[1]))
        print(f"{day} n={v['n']} pnl={v['pnl']:+.1f}  {rs}", flush=True)
    print("n_trades", len(trades), "sum_pnl", round(sum(float(t.get("pnl") or 0) for t in trades), 1), flush=True)


if __name__ == "__main__":
    main()
