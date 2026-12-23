# -*- coding: utf-8 -*-
"""D fade3 基线：2025-01 成交分桶 + 杀手日。每月重开 500。"""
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
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_fade3_exit_monthly_jan25_sep26 import _ov  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_fade3_jan25_loss.json"


def main() -> None:
    ov = _ov()
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    job = ("A_bj01_sm_slv06_fade3_diag", "A", "jan25", ov, "1m")
    t0 = ovn._ms("2025-01-01")
    t1 = ovn._ms("2025-02-01") - ovn.bt.HOUR_MS
    ovn._init(t0, t1)
    r = ovn._run_one(job)
    trades = list(r.get("trades") or [])
    # _run_one already wrote trades if keep; reload for safety
    tp = FLOW / "F_trades_A_bj01_sm_slv06_fade3_diag_jan25.json"
    if tp.exists():
        trades = json.loads(tp.read_text(encoding="utf-8"))

    buckets: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    day_pnl: dict[str, float] = defaultdict(float)
    win_pnl = lose_pnl = 0.0
    n_win = n_lose = 0
    for t in trades:
        reason = str(t.get("reason") or "?")
        side = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        key = f"{reason}|{side}"
        buckets[key]["n"] += 1
        buckets[key]["pnl"] += pnl
        day = str(t.get("day") or t.get("entry_bj") or "")[:10]
        day_pnl[day] += pnl
        if pnl >= 0:
            win_pnl += pnl
            n_win += 1
        else:
            lose_pnl += pnl
            n_lose += 1

    worst_days = sorted(
        ({"day": d, "pnl": round(p, 1)} for d, p in day_pnl.items()),
        key=lambda x: x["pnl"],
    )[:8]
    worst_trades = sorted(trades, key=lambda t: float(t.get("pnl") or 0))[:12]
    worst_rows = [
        {
            "day": str(t.get("day") or "")[:10],
            "inst": t.get("inst"),
            "side": t.get("side"),
            "reason": t.get("reason"),
            "pnl": round(float(t.get("pnl") or 0), 1),
            "entry_bj": t.get("entry_bj"),
            "exit_bj": t.get("exit_bj"),
            "hold_h": t.get("hold_h"),
            "rank_ret": t.get("rank_ret"),
        }
        for t in worst_trades
    ]
    bucket_rows = {
        k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
        for k, v in sorted(buckets.items(), key=lambda kv: kv[1]["pnl"])
    }
    out = {
        "equity_end": r.get("equity_end"),
        "n_enter": r.get("n_enter"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "n_shallow_mae": r.get("n_shallow_mae"),
        "n_fade3_exit": r.get("n_fade3_exit"),
        "n_vh_exit": r.get("n_vh_exit"),
        "n_park4_exit": r.get("n_park4_exit"),
        "n_ct_shape": r.get("n_ct_shape"),
        "n_major_flat": r.get("n_major_flat"),
        "n_win": n_win,
        "n_lose": n_lose,
        "win_pnl": round(win_pnl, 1),
        "lose_pnl": round(lose_pnl, 1),
        "buckets": bucket_rows,
        "worst_days": worst_days,
        "worst_trades": worst_rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    print(f"OUT {OUT}", flush=True)


if __name__ == "__main__":
    main()
