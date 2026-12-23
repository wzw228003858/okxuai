# -*- coding: utf-8 -*-
"""Fill D 打板基线 sep26 only (OV = ledger jan–aug runner). jan26 keep seed 194.5."""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_WORKERS"] = os.environ.get("BT_WORKERS") or "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
SEED = FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json"
TAG = "A_bj01_ps60_h1div"
MONTHS = ["jan26", "sep26"]
MONTH_END = {"jan26": "2026-01-31", "sep26": "2026-09-30"}
WORKERS = max(1, min(2, int(os.environ.get("BT_WORKERS") or 2)))

# Exact OV from runs/bt_flows/_bt_bj01_ps60_h1div_jan_aug.py (+ pad_other from recommend)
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


def _last_eq_dd(lab: str) -> tuple[float, float]:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty daily {lab}")
    return float(last["已实现权益"]), float(last.get("累计最大回撤%") or 0.0)


def _update_seed(got: dict[str, dict]) -> None:
    raw: dict = {}
    if SEED.exists():
        raw = json.loads(SEED.read_text(encoding="utf-8"))
    star = raw.setdefault("a5g05_cs2_mfb10", {})
    cool = star.setdefault("bj01_ps60_h1div", {})
    for lab, cell in got.items():
        cool[lab] = {
            "eq": round(float(cell["eq"]), 1),
            "dd": round(float(cell["dd"]), 2),
            "src": [f"runs/bt_flows/F_overnight_{TAG}_{lab}_daily.csv"],
            "note": "D台账补齐 2026-10-02（原栈 OV，hold=1m）",
        }
    settings = raw.setdefault("_settings", {})
    settings["as_of"] = "2026-10-02"
    settings["filled_months"] = sorted(cool.keys())
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SEED updated", SEED, flush=True)


def main() -> None:
    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(OV)

    jobs = []
    for lab in MONTHS:
        p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
        jobs.append((TAG, "A", lab, ov, "1m"))

    print(f"jobs={len(jobs)} workers={WORKERS} tag={TAG} months={MONTHS}", flush=True)
    t0 = time.perf_counter()
    got: dict[str, dict] = {}
    wins = [ovn._win(j[2]) for j in jobs]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=ovn._init,
        initargs=(keep, last),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            r = fut.result()
            print(
                "DONE",
                r.get("key"),
                "eq",
                r.get("equity_end"),
                "err",
                r.get("error"),
                flush=True,
            )
            key = str(r.get("key") or "")
            if "/" in key and r.get("error") is None and r.get("equity_end") is not None:
                _tag, lab = key.split("/", 1)
                eq, dd = _last_eq_dd(lab)
                end = str(
                    list(
                        csv.DictReader(
                            open(
                                FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
                                encoding="utf-8-sig",
                            )
                        )
                    )[-1].get("日期")
                    or ""
                )
                if end != MONTH_END[lab]:
                    raise SystemExit(f"incomplete {lab} end={end} want={MONTH_END[lab]}")
                got[lab] = {"eq": eq, "dd": dd}
                print(f"RESULT {lab} eq={eq:.1f} dd={dd:.1f}", flush=True)
            elif r.get("error"):
                raise SystemExit(f"fail {key}: {r.get('error')}")

    print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)
    if len(got) != len(MONTHS):
        raise SystemExit(f"missing months: {[m for m in MONTHS if m not in got]}")
    _update_seed(got)


if __name__ == "__main__":
    main()
