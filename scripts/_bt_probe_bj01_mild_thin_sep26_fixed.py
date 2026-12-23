# -*- coding: utf-8 -*-
"""Sep26 only: mild_thin after full-pool vol-cut fix. Sequential 1m."""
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
TAG = "A_bj01_mild_thin"
OUT = FLOW / "F_probe_bj01_mild_thin_sep26_fixed.json"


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
    print("=== mild_thin sep26 fixed vol-cut ===", flush=True)
    r = ovn._run_one((TAG, "A", LAB, ov, "1m"))
    last_row = None
    with (FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv").open(
        encoding="utf-8-sig", newline=""
    ) as f:
        for row in csv.DictReader(f):
            last_row = row
    assert last_row
    payload = {
        "eq": round(float(last_row["已实现权益"]), 1),
        "dd": round(float(last_row.get("累计最大回撤%") or 0), 2),
        "end": last_row.get("日期"),
        "n_skip_thin": int((r or {}).get("n_skip_bj01_thin") or 0),
        "n_enter": int((r or {}).get("n_enter") or 0),
        "error": (r or {}).get("error"),
        "note": "full-pool vol cut + primary-side refill; no double-skip",
        "ref_buggy_sep_mildthin": 695.7,
        "ref_head1_sep": 245.8,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(payload, "wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
