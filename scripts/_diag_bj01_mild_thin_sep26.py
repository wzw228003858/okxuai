# -*- coding: utf-8 -*-
"""Sep26 only: mild_thin baseline + keep_trades + loss buckets."""
from __future__ import annotations

import csv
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
LAB = "sep26"
TAG = "A_bj01_mild_thin"
OUT = FLOW / "F_diag_bj01_mild_thin_sep26.json"


def main() -> None:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": False,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    for p in (
        FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv",
        FLOW / f"F_trades_{TAG}_{LAB}.json",
    ):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    print("=== mild_thin sep26 diag ===", flush=True)
    r = ovn._run_one((TAG, "A", LAB, ov, "1m"))

    daily_p = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    rows = list(csv.DictReader(daily_p.open(encoding="utf-8-sig")))
    def ff(row, k):
        try:
            return float(row.get(k) or 0)
        except Exception:
            return 0.0
    worst = sorted(rows, key=lambda x: ff(x, "当日盈亏"))[:10]
    trades = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))

    by_reason: dict[str, list] = defaultdict(lambda: [0, 0.0])
    by_side_reason: dict[str, list] = defaultdict(lambda: [0, 0.0])
    by_day: dict[str, list] = defaultdict(lambda: [0, 0.0])
    for t in trades:
        reason = str(t.get("reason") or t.get("exit_reason") or "?")
        side = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        day = str(t.get("day") or "")[:10]
        by_reason[reason][0] += 1
        by_reason[reason][1] += pnl
        by_side_reason[f"{side}/{reason}"][0] += 1
        by_side_reason[f"{side}/{reason}"][1] += pnl
        by_day[day][0] += 1
        by_day[day][1] += pnl

    payload = {
        "eq": round(float(rows[-1]["已实现权益"]), 1),
        "dd": round(ff(rows[-1], "累计最大回撤%"), 2),
        "n_enter": int((r or {}).get("n_enter") or 0),
        "n_skip_thin": int((r or {}).get("n_skip_bj01_thin") or 0),
        "n_trades": len(trades),
        "by_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_reason.items(), key=lambda x: x[1][1])
        },
        "by_side_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_side_reason.items(), key=lambda x: x[1][1])
        },
        "worst_days_daily": [
            {
                "day": x.get("日期"),
                "pnl": ff(x, "当日盈亏"),
                "eq": ff(x, "已实现权益"),
                "ent": x.get("开仓"),
                "sl": x.get("止损"),
                "trail": x.get("追踪"),
            }
            for x in worst
        ],
        "worst_trade_days": [
            {"day": d, "n": v[0], "pnl": round(v[1], 1)}
            for d, v in sorted(by_day.items(), key=lambda x: x[1][1])[:12]
        ],
        "note": "mild_thin full-pool vol; focus Sep loss mech before other months",
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
