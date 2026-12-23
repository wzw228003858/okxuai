# -*- coding: utf-8 -*-
"""Jan 2025 loss split on the vh baseline. Writes trades; does not touch the ledger CSV."""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _bt_probe_bj01_vh_exit_monthly_jan25_sep26 as vh  # noqa: E402
import _overnight_ac_opt_loop as ovn  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_vh_jan25_diag"
OUT = FLOW / "F_diag_vh_jan25_loss.json"


def main() -> None:
    ov = vh._ov()
    ov["keep_trades"] = True
    lab = "jan25"
    _lab, start, end = ovn._win(lab)
    keep_ms = ovn._ms(start)
    last_ms = ovn._ms(end) - ovn.bt.HOUR_MS
    job = (TAG, "A", lab, ov, "1m")
    print("jobs=1 workers=1 knife=vh_exit jan25 keep_trades", flush=True)
    with ProcessPoolExecutor(
        max_workers=1, initializer=ovn._init, initargs=(keep_ms, last_ms)
    ) as ex:
        r = ex.submit(ovn._run_one, job).result()
    if r.get("error"):
        raise SystemExit(str(r["error"]))
    trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
    buckets: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        key = f"{t.get('reason')}|{t.get('side')}"
        buckets[key]["n"] += 1
        buckets[key]["pnl"] += float(t.get("pnl") or 0)
    losers = sorted(trades, key=lambda t: float(t.get("pnl") or 0))[:25]
    by_day: dict[str, float] = defaultdict(float)
    for t in trades:
        by_day[str(t.get("day"))] += float(t.get("pnl") or 0)
    worst_days = sorted(by_day.items(), key=lambda kv: kv[1])[:8]
    day_detail = {}
    for day, _pnl in worst_days:
        rows = [t for t in trades if str(t.get("day")) == day]
        rows.sort(key=lambda t: float(t.get("pnl") or 0))
        day_detail[day] = [
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": t.get("pnl"),
                "entry": t.get("entry_bj"),
                "exit": t.get("exit_bj"),
                "px_ret": t.get("px_ret"),
            }
            for t in rows
        ]
    summary = {
        "equity_end": r.get("equity_end"),
        "n_enter": r.get("n_enter"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "n_vh_exit": r.get("n_vh_exit"),
        "n_ct_shape": r.get("n_ct_shape"),
        "buckets": {k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in sorted(buckets.items(), key=lambda kv: kv[1]["pnl"])},
        "worst_days": [{"day": d, "pnl": round(p, 1)} for d, p in worst_days],
        "worst_trades": [
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": t.get("pnl"),
                "day": t.get("day"),
                "entry": t.get("entry_bj"),
                "exit": t.get("exit_bj"),
                "px_ret": t.get("px_ret"),
            }
            for t in losers
        ],
        "day_detail": day_detail,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"eq": summary["equity_end"], "buckets": summary["buckets"], "worst_days": summary["worst_days"]}, ensure_ascii=False), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
