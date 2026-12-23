# -*- coding: utf-8 -*-
"""Fill A/C ledger 2025 months for current baselines.

A = ugl_dom + carry (台账唯一基线)
C = blag4 (entry_btc_lag_min=4) + carry

Writes sidecar + rebuilds ledgers after all months finish (also patches
sidecar as each job completes so crashes keep progress).

  python scripts/_fill_ac_y25_ledger.py
  BT_WORKERS=8 python scripts/_fill_ac_y25_ledger.py
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)  # align instruments; 1H already filled for 2025
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.setdefault("BT_KEEP_TRADES", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
    "oct25",
    "nov25",
    "dec25",
]
MONTH_END = {
    "jan25": "2025-01-31",
    "feb25": "2025-02-28",
    "mar25": "2025-03-31",
    "apr25": "2025-04-30",
    "may25": "2025-05-31",
    "jun25": "2025-06-30",
    "jul25": "2025-07-31",
    "aug25": "2025-08-31",
    "sep25": "2025-09-30",
    "oct25": "2025-10-31",
    "nov25": "2025-11-30",
    "dec25": "2025-12-31",
}
NOTE = (
    "2026-09-30 台账补齐25年：现基线复测（A=ugl_dom+carry；C=blag4+carry）。"
)
WORKERS = max(1, min(14, int(os.environ.get("BT_WORKERS") or 8)))

BOOKS = [
    (
        "A",
        "ugl_dom",
        "A_carry",
        {
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.01,
            "dom_amp_ratio": 2.0,
            "dom_count_margin": 2,
            "skip_board_head": 1,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
        },
        FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json",
        "a5g05_cs2_mfb10",
        "ugl_dom",
    ),
    (
        "C",
        "1m",
        "C_blag4",
        {
            "trail_arm": 0.05,
            "trail_gap": 0.015,
            "day_green_trail_arm": 0.07,
            "day_green_trail_gap": 0.015,
            "trail_wide_if_acct_green": True,
            "max_new_at_open": 2,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.005,
            "entry_btc_lag_min": 4,
        },
        FLOW / "F_OLDPATH_1M_C_SEED.json",
        "t03_a7g15_blag4",
        "",
    ),
]


def _month_done(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _last_eq_dd(tag: str, lab: str) -> tuple[float, float]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last or last.get("已实现权益") in (None, ""):
        raise RuntimeError(f"no equity row {p}")
    return float(last["已实现权益"]), float(last.get("累计最大回撤%") or 0.0)


def _patch_one(book_row: tuple, lab: str) -> None:
    _book, _kind, tag, _ov, path, star, nest = book_row
    eq, dd = _last_eq_dd(tag, lab)
    raw = json.loads(path.read_text(encoding="utf-8"))
    node = raw.setdefault(star, {})
    if nest:
        node = node.setdefault(nest, {})
    node[lab] = {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "src": [f"runs/bt_flows/F_overnight_{tag}_{lab}_daily.csv"],
        "note": NOTE,
    }
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"PATCH {star}/{nest or '-'} {lab} eq={eq:.1f} dd={dd:.2f}", flush=True)


def _rebuild() -> None:
    subprocess.check_call([sys.executable, str(ROOT / "scripts" / "_rebuild_stars_ledger.py")])
    subprocess.check_call([sys.executable, str(ROOT / "scripts" / "_rebuild_c_stars_ledger.py")])


def main() -> None:
    book_by_tag = {row[2]: row for row in BOOKS}
    # Month batches so IntraBar majors warm runs (span ≤40d). Full-year init skips warm.
    errors: list[str] = []
    for lab in MONTHS:
        jobs: list[tuple] = []
        for book, kind, tag, ov_extra, _path, _star, _nest in BOOKS:
            base = dict(ovn.BASE_A if book == "A" else ovn.BASE_C)
            ov = apply_spec_to_bt_kwargs(base, get_spec(kind))
            ov.update(ov_extra)
            if _month_done(tag, lab):
                print("SKIP", f"{tag}/{lab}", flush=True)
                try:
                    _patch_one(book_by_tag[tag], lab)
                except Exception as e:
                    print("SKIP-PATCH-FAIL", tag, lab, e, flush=True)
                continue
            jobs.append((tag, book, lab, ov, "1m"))
        if not jobs:
            continue
        w = min(WORKERS, len(jobs))
        print(
            f"FILL y25 month={lab} jobs={len(jobs)} workers={w} books=A_carry,C_blag4",
            flush=True,
        )
        wins = [ovn._win(j[2]) for j in jobs]
        keep = min(ovn._ms(w_[1]) for w_ in wins)
        last = max(ovn._ms(w_[2]) for w_ in wins) - ovn.bt.HOUR_MS
        with ProcessPoolExecutor(
            max_workers=w, initializer=ovn._init, initargs=(keep, last)
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                r = fut.result()
                key = str(r.get("key") or "")
                print(
                    "DONE",
                    key,
                    "eq",
                    r.get("equity_end"),
                    "enter",
                    r.get("n_enter"),
                    "sl",
                    r.get("n_sl"),
                    "err",
                    r.get("error"),
                    flush=True,
                )
                if r.get("error"):
                    errors.append(f"{key}: {r.get('error')}")
                    continue
                if "/" not in key or r.get("equity_end") is None:
                    continue
                tag, mon = key.split("/", 1)
                row = book_by_tag.get(tag)
                if row is None:
                    continue
                try:
                    _patch_one(row, mon)
                except Exception as e:
                    errors.append(f"patch {key}: {e}")

    print("REBUILD ledgers", flush=True)
    _rebuild()
    if errors:
        print("ERRORS", len(errors), flush=True)
        for e in errors:
            print(" ", e, flush=True)
        raise SystemExit(1)
    print("FILL y25 OK", datetime.now().isoformat(timespec="seconds"), flush=True)


if __name__ == "__main__":
    main()
