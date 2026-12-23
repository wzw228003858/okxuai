# -*- coding: utf-8 -*-
"""D jan26 re-run with skip_board_head=2 (explicit head2, once at pool)."""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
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
SEED = FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json"
TAG = "A_bj01_ps60_h1div"
LAB = "jan26"
MONTH_END = "2026-01-31"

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
    "skip_board_head": 2,  # 规定：跳前2名，组池一次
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
    "stop_at_min_eq": False,
}


def main() -> None:
    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(OV)
    p = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass
    job = (TAG, "A", LAB, ov, "1m")
    print(f"jobs=1 workers=1 tag={TAG} month={LAB} skip_board_head=2", flush=True)
    t0 = time.perf_counter()
    w = ovn._win(LAB)
    keep = ovn._ms(w[1])
    last = ovn._ms(w[2]) - ovn.bt.HOUR_MS
    with ProcessPoolExecutor(
        max_workers=1, initializer=ovn._init, initargs=(keep, last)
    ) as ex:
        r = ex.submit(ovn._run_one, job).result()
    print("DONE", r.get("key"), "eq", r.get("equity_end"), "err", r.get("error"), flush=True)
    if r.get("error"):
        raise SystemExit(r["error"])
    rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
    end = str(rows[-1].get("日期") or "")
    eq = float(rows[-1]["已实现权益"])
    dd = float(rows[-1].get("累计最大回撤%") or 0)
    print(
        f"RESULT {LAB} end={end} eq={eq:.1f} dd={dd:.1f} days={len(rows)} "
        f"day1_eq={float(rows[0]['已实现权益']):.1f}",
        flush=True,
    )
    if end != MONTH_END:
        raise SystemExit(f"incomplete end={end}")
    raw = json.loads(SEED.read_text(encoding="utf-8")) if SEED.exists() else {}
    cool = raw.setdefault("a5g05_cs2_mfb10", {}).setdefault("bj01_ps60_h1div", {})
    cool[LAB] = {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "src": [f"runs/bt_flows/F_overnight_{TAG}_{LAB}_daily.csv"],
        "note": "2026-10-02 head2=skip_board_head:2 组池一次；对照旧双跳≈194.5 / 单跳1=87.6",
        "prev_eq_double_skip1": 194.5,
        "prev_eq_single_skip1": 87.6,
    }
    raw.setdefault("_settings", {})["as_of"] = "2026-10-02"
    raw["_settings"]["skip_board_head"] = 2
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SEED updated", flush=True)
    print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
