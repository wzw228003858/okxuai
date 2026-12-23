# -*- coding: utf-8 -*-
"""Re-run D baseline jan26 with keep_trades for loss diagnosis. No ledger/recommend change."""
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
os.environ["BT_WORKERS"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_ps60_h1div"
LAB = "jan26"

OV = {
    "bj01_rev_entry": True,
    "bj01_entry_hours": (0, 1),
    "bj01_wave_n": 3,
    "bj01_wave_frac": 0.5,
    "bj01_min_abs_ret": 0.02,
    "bj01_turn_thr": 0.0,
    "bj01_dom_amp_ratio": 1.0,
    "bj01_scan_n": 80,
    "allow_mid_refill": False,
    "day_flow_mode": "off",
    "major_up_flip_long": False,
    "day_regime_tight_block_entry": False,
    "max_slots": 6,
    "skip_board_head": 1,
    "bj01_skip_head_long_only": False,
    "skip_dd_6h": 0.0,
    "trail_arm": 0.03,
    "trail_gap": 0.005,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.01,
    "trail_split_2": False,
    "trail_confirm_sec": 0.0,
    "trail_confirm_1m": 0,
    "flat_bj_carry_1h": True,
    "flat_loss_bj_open": False,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "major_flat_min_btc": 0.008,
    "majors_maps_bar_ms": 60_000,
    "peak_stall_min": 60.0,
    "peak_stall_cap": 0.01,
    "bj01_skip_h1_after_h0_long_div": True,
}


def main() -> None:
    daily = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    trades_p = FLOW / f"F_trades_{TAG}_{LAB}.json"
    daily.unlink(missing_ok=True)
    trades_p.unlink(missing_ok=True)

    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(OV)
    print("running jan26 keep_trades=1 ...", flush=True)
    from concurrent.futures import ProcessPoolExecutor

    job = (TAG, "A", LAB, ov, "1m")
    w = ovn._win(LAB)
    keep = ovn._ms(w[1])
    last = ovn._ms(w[2]) - ovn.bt.HOUR_MS
    with ProcessPoolExecutor(
        max_workers=1, initializer=ovn._init, initargs=(keep, last)
    ) as ex:
        r = ex.submit(ovn._run_one, job).result()
    print("result", r.get("equity_end"), r.get("error"), flush=True)
    if r.get("error"):
        raise SystemExit(r["error"])

    last = None
    with daily.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    eq = float(last["已实现权益"])
    print(f"end_eq={eq:.1f}", flush=True)
    assert abs(eq - 194.5) < 0.2, f"path drift eq={eq}"

    trades = json.loads(trades_p.read_text(encoding="utf-8"))
    print(f"n_trades={len(trades)} sum_pnl={sum(t['pnl'] for t in trades):+.1f} last_eq_after={trades[-1]['eq_after']:.1f}")


if __name__ == "__main__":
    main()
