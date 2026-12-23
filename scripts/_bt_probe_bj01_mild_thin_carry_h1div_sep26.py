# -*- coding: utf-8 -*-
"""Sep26 only: mild_thin × (carry × h1div) grid. workers=min(jobs,6)."""
from __future__ import annotations

import csv
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_mild_thin_carry_h1div_sep26.json"
MAX_WORKERS = 6

KNIVES = [
    ("mt_c1_h0", True, False),   # baseline mild_thin + carry
    ("mt_c1_h1", True, True),    # +h1div
    ("mt_c0_h0", False, False),  # 关 carry
    ("mt_c0_h1", False, True),   # 关 carry + h1div
]


def _ov(carry: bool, h1div: bool) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
            "flat_bj_carry_1h": bool(carry),
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": bool(h1div),
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _last_eq(tag: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, tag
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
    }


def main() -> None:
    jobs = []
    for name, carry, h1div in KNIVES:
        tag = f"A_bj01_{name}"
        jobs.append((tag, "A", LAB, _ov(carry, h1div), "1m"))
        for p in (
            FLOW / f"F_overnight_{tag}_{LAB}_daily.csv",
            FLOW / f"F_trades_{tag}_{LAB}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win(LAB)[1])
    last_ms = ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} lab={LAB}", flush=True)
    results = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, _l, ov, _p = futs[fut]
            name = tag.replace("A_bj01_", "")
            r = fut.result() or {}
            cell = {
                "carry": bool(ov.get("flat_bj_carry_1h")),
                "h1div": bool(ov.get("bj01_skip_h1_after_h0_long_div")),
                "n_skip_h1": int(r.get("n_skip_bj01_h1_h0div") or 0),
                "n_skip_thin": int(r.get("n_skip_bj01_thin") or 0),
                "n_enter": int(r.get("n_enter") or 0),
                "error": r.get("error"),
            }
            if not r.get("error"):
                cell.update(_last_eq(tag))
            results[name] = cell
            print("DONE", name, cell, flush=True)
            OUT.write_text(
                json.dumps(
                    {
                        "note": "sep26 mild_thin × carry × h1div; ref dirty695 / fixed305 / head1_c0=492",
                        "results": results,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
