# -*- coding: utf-8 -*-
"""Rerun A ledger oct25–sep26.

Stack = D 当前打板，只保留 A 的仓位和开仓时间：
每小时 0–23，8 仓、每仓总权益×0.9/8、一波可补到 8。
移动止损用 D 现口径 trail_1m_close。跑完写入台账基线格。
"""
from __future__ import annotations

import calendar
import csv
import json
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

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
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_A_bj01_h24_s8_ledger.json"
SEED = FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json"
TAG = "A_bj01_h24_s8"
STAR = "a5g05_cs2_mfb10"
COOL = "ugl_dom"
NOTE = (
    "2026-10-12 A复用D打板。开仓小时0-23；仓位总仓8、每仓总权益×0.9/8、一波可补到8。"
    "trail_1m_close。窗 oct25–sep26。"
)
MONTHS = [
    "oct25",
    "nov25",
    "dec25",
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


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


MONTH_END = {lab: _month_end(lab) for lab in MONTHS}


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(
        {
            "bj01_entry_hours": tuple(range(24)),
            "bj01_wave_n": 8,
            "bj01_new_per_wave": 0,
            "max_slots": 8,
            "fixed_slot_frac": 0.9,
            "trail_1m_close": True,
            "min_abs_ret": 0.02,
            "major_up_policy": "",
            "major_up_thr_no_entry": False,
            "keep_trades": False,
        }
    )
    return ov


def _last_eq(lab: str) -> dict:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{TAG}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
        "src": [str(p.relative_to(ROOT)).replace("\\", "/")],
    }


def _csv_ok(lab: str) -> bool:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 6)))


def _load_seed() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))


def _save_seed(raw: dict) -> None:
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _patch_month(lab: str, cell: dict) -> None:
    raw = _load_seed()
    node = raw.setdefault(STAR, {}).setdefault(COOL, {})
    node[lab] = {
        "eq": cell["eq"],
        "dd": cell["dd"],
        "src": cell["src"],
        "note": NOTE,
        "complete": True,
        "early_stop": False,
        "end": cell["end"],
        "n_enter": cell.get("n_enter"),
        "n_sl": cell.get("n_sl"),
        "n_trail": cell.get("n_trail"),
    }
    _save_seed(raw)
    print(f"patched {SEED.name} {lab}", flush=True)


def _blank_window() -> None:
    """First launch: keep a seed backup, then clear the living cool for this window."""
    bak = FLOW / "F_OLDPATH_UGL_DOM_A_SEED.before_oct25_sep26.json"
    bak.write_text(SEED.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"backed up seed -> {bak.name}", flush=True)
    raw = _load_seed()
    node = raw.setdefault(STAR, {}).setdefault(COOL, {})
    for key in list(node.keys()):
        node.pop(key, None)
    _save_seed(raw)
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass


def _rebuild() -> int:
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print(f"rebuild exit={rc}", flush=True)
    return rc


def _dump(by: dict) -> None:
    OUT.write_text(
        json.dumps(
            {"note": NOTE, "months": MONTHS, "tag": TAG, "by": by},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _run_wave(labs: list[str], ov: dict, by: dict) -> None:
    jobs = []
    for lab in labs:
        if _csv_ok(lab):
            row = _last_eq(lab)
            by[lab] = row
            print(f"  resume {lab} eq={row['eq']} dd={row['dd']}", flush=True)
            _patch_month(lab, row)
            continue
        jobs.append((TAG, "A", lab, ov, "1m"))
    if not jobs:
        return
    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(labs[0])[1])
    last_ms = ovn._ms(ovn._win(labs[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} tag={TAG} "
        f"hours=0-23 slots=8 frac=0.9 wave={labs[0]}..{labs[-1]}",
        flush=True,
    )
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(r["error"])
                if not _csv_ok(lab):
                    raise RuntimeError(
                        f"csv incomplete {lab} last={_last_eq(lab).get('end')}"
                    )
                row = {
                    **_last_eq(lab),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                }
                by[lab] = row
                print(
                    f"  {TAG}/{lab} eq={row['eq']} dd={row['dd']} "
                    f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']}",
                    flush=True,
                )
                _patch_month(lab, row)
                _dump(by)
                _rebuild()
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {TAG}/{lab}: {e}", flush=True)
                _dump(by)


def main() -> None:
    from okxuai.history import ensure_missing_usdt_swap_1h

    os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
    os.environ.pop("OKXUAI_BT_SKIP_UNIVERSE_SYNC", None)
    info = ensure_missing_usdt_swap_1h()
    print(f"universe sync new_n={info.get('new_n')} skipped={info.get('skipped')}", flush=True)
    os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
    bak = FLOW / "F_OLDPATH_UGL_DOM_A_SEED.before_oct25_sep26.json"
    if not bak.exists():
        _blank_window()
        _rebuild()
    ov = _ov()
    by: dict[str, dict] = {}
    for i in range(0, len(MONTHS), 6):
        _run_wave(MONTHS[i : i + 6], ov, by)
    _dump(by)
    _rebuild()
    missing = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is None]
    if missing:
        print(f"incomplete — {missing}", flush=True)
        return
    print("all months done", flush=True)


if __name__ == "__main__":
    main()
