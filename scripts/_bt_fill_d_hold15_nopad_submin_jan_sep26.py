# -*- coding: utf-8 -*-
"""Rerun D living ledger jan–sep26 after 1m single-side submin timing.

Books: bj01_hold15 (打板基线) + bj01_nopad. Force overwrite daily CSVs.
Compound eq*0.95/n. Recommend untouched until user says.
"""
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
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
NOTE = "2026-10-05 打板基线/nopad 重测：1m 单侧也下钻秒级"
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
MONTH_END = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "mar26": "2026-03-31",
    "apr26": "2026-04-30",
    "may26": "2026-05-31",
    "jun26": "2026-06-30",
    "jul26": "2026-07-31",
    "aug26": "2026-08-31",
    "sep26": "2026-09-30",
}
BOOKS = [
    ("hold15", "A_bj01_dt_hold15", "bj01_hold15", FLOW / "F_OLDPATH_BJ01_HOLD15_A_SEED.json", {}),
    (
        "nopad",
        "A_bj01_h15_nopad",
        "bj01_nopad",
        FLOW / "F_OLDPATH_BJ01_NOPAD_A_SEED.json",
        {"bj01_pad_other": False},
    ),
]


def _cpu_workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or cap)))


def _ov(extra: dict) -> dict:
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
            "bj01_pad_other": True,
            "bj01_dom_amp_ratio": 2.0,
            "bj01_min_abs_ret": 0.02,
            "bj01_skip_h1_after_h0_long_div": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
            "entry_skip_prior1h_ext": 0.0,
            "sl_sibling_flat": False,
            "skip_dd_6h": 0.10,
            "bj01_pool_skip_blocked": True,
            "div_exit_thr": 0.015,
            "div_entry_thr": 0.015,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 900.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "keep_trades": False,
            "stop_at_min_eq": False,
        }
    )
    ov.update(extra)
    return ov


def _read_last(tag: str, lab: str) -> dict | None:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return None
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        return None
    eq = float(last["已实现权益"])
    dd = float(last.get("累计最大回撤%") or 0)
    end = str(last.get("日期") or "")
    return {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
        "note": NOTE,
        "complete": end == MONTH_END[lab],
        "early_stop": eq < 200,
        "end": end,
    }


def main() -> None:
    months = [
        m.strip()
        for m in os.environ.get("BT_MONTHS", ",".join(MONTHS)).split(",")
        if m.strip()
    ]
    jobs = []
    for _name, tag, _cool, _seed, extra in BOOKS:
        ov = _ov(extra)
        for lab in months:
            jobs.append((tag, "A", lab, dict(ov), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = _cpu_workers(len(jobs))
    wins = [ovn._win(lab) for lab in months]
    keep_ms = min(ovn._ms(w[1]) for w in wins)
    last_ms = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)

    results: dict[tuple[str, str], dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): (j[0], j[2]) for j in jobs}
        for fut in as_completed(futs):
            tag, lab = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"error": str(e)}
            cell = _read_last(tag, lab)
            if cell is None:
                cell = {
                    "eq": None,
                    "dd": None,
                    "src": [],
                    "note": NOTE,
                    "complete": False,
                    "early_stop": False,
                    "end": None,
                    "error": (r or {}).get("error") or "missing_daily_csv",
                }
            elif (r or {}).get("error"):
                cell["error"] = r["error"]
                cell["complete"] = False
            results[(tag, lab)] = cell
            print(f"DONE {tag}/{lab} {cell}", flush=True)

    for _name, tag, cool, seed, _extra in BOOKS:
        cells = {lab: results.get((tag, lab), {}) for lab in months}
        seed.write_text(
            json.dumps({"a5g05_cs2_mfb10": {cool: cells}}, ensure_ascii=False, indent=2)
            + "\n",
            encoding="utf-8",
        )
        print("seed", seed, flush=True)

    import _rebuild_d_stars_ledger as reb  # noqa: E402

    reb.main()
    n_ok = sum(1 for c in results.values() if c.get("complete"))
    print(f"done ok={n_ok}/{len(jobs)}", flush=True)


if __name__ == "__main__":
    main()
