# -*- coding: utf-8 -*-
"""Fill D baseline mild_thin jan–sep26. Parallel: workers=min(jobs, 6)."""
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
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_mild_thin"
SEED = FLOW / "F_OLDPATH_BJ01_MILD_THIN_A_SEED.json"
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
NOTE = "2026-10-03 打板基线=mild_thin_skip（全池vol分位；无双跳；关ps60/h1div）"
MAX_WORKERS = 6


def _ov() -> dict:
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
            "keep_trades": False,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _read_last(lab: str) -> dict | None:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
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
    return {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
        "note": NOTE,
        "complete": True,
        "early_stop": eq < 200,
        "end": last.get("日期"),
        "n_skip_bj01_thin": None,
    }


def main() -> None:
    months = [
        m.strip()
        for m in os.environ.get("BT_MONTHS", ",".join(MONTHS)).split(",")
        if m.strip()
    ]
    ov = _ov()
    jobs = [(TAG, "A", lab, dict(ov), "1m") for lab in months]
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    wins = [ovn._win(lab) for lab in months]
    keep_ms = min(ovn._ms(w[1]) for w in wins)
    last_ms = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)

    for lab in months:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    cells: dict = {}
    if SEED.exists():
        try:
            cells = (
                json.loads(SEED.read_text(encoding="utf-8")).get("a5g05_cs2_mfb10") or {}
            ).get("bj01_mild_thin") or {}
        except Exception:
            cells = {}

    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j[2] for j in jobs}
        for fut in as_completed(futs):
            lab = futs[fut]
            r = fut.result()
            results.append(r or {})
            cell = _read_last(lab)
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
            else:
                cell["n_skip_bj01_thin"] = int((r or {}).get("n_skip_bj01_thin") or 0)
                cell["n_enter"] = int((r or {}).get("n_enter") or 0)
                if (r or {}).get("error"):
                    cell["error"] = r["error"]
                    cell["complete"] = False
            cells[lab] = cell
            print(f"DONE {lab} {cell}", flush=True)
            payload = {"a5g05_cs2_mfb10": {"bj01_mild_thin": cells}}
            SEED.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

    print("seed", SEED, flush=True)
    import _rebuild_d_stars_ledger as reb  # noqa: E402

    reb.main()
    print("ledger rebuilt", flush=True)
    n_ok = sum(1 for c in cells.values() if c.get("complete"))
    print(f"done ok={n_ok}/{len(months)}", flush=True)


if __name__ == "__main__":
    main()
