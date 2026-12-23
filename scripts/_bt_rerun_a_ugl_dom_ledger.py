# -*- coding: utf-8 -*-
"""Rerun A living ugl_dom ledger months that already have cells.

Force overwrite daily CSVs. Stack = 现网 A 基线（ugl_dom + carry + head1 +
dom2 + divx1.5/mfb0.8）。Engine = current parity（市价 exit_slip 一次、
fee=taker×2、funding 对冲关；影线触发价+slip；1s 自 2026-05-01）。
Recommend untouched.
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
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_A_ugl_dom_rerun_ledger.json"
SEED = FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json"
TAG = "A_carry"
STAR = "a5g05_cs2_mfb10"
COOL = "ugl_dom"
NOTE = (
    "2026-10-07 A台账已有格重跑：ugl_dom+carry；"
    "市价exit_slip一次+费用taker×2+funding对冲关；影线触发价+slip；1s自2026-05-01"
)

# Living cells currently filled in F_STARS_LEDGER.md
MONTHS = [
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
]


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


MONTH_END = {lab: _month_end(lab) for lab in MONTHS}


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("ugl_dom"))
    ov.update(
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
            "major_flat_min_btc": 0.008,
            "div_exit_thr": 0.015,
            "div_entry_thr": 0.015,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 1800.0,
            "div_entry_max_lead": 0.05,
            "div_cool_h": 1.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
            "major_flat_short_cool_h": 2.0,
            "short_sl_board_cool_bj_day": True,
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


def _patch_seed(by: dict) -> None:
    raw = json.loads(SEED.read_text(encoding="utf-8"))
    node = raw.setdefault(STAR, {}).setdefault(COOL, {})
    for lab in MONTHS:
        cell = by[lab]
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
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"patched {SEED.name}", flush=True)


def main() -> None:
    jobs = []
    ov = _ov()
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        jobs.append((TAG, "A", lab, ov, "1m"))
    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} tag={TAG} months={MONTHS}", flush=True)
    by: dict[str, dict] = {}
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
                    f"  {TAG}/{lab} eq={row['eq']} "
                    f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {TAG}/{lab}: {e}", flush=True)

    OUT.write_text(
        json.dumps(
            {"note": NOTE, "months": MONTHS, "tag": TAG, "by": by},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    if not all(by.get(lab, {}).get("eq") is not None for lab in MONTHS):
        print("incomplete — skip seed/rebuild", flush=True)
        return
    _patch_seed(by)
    rc = subprocess.call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print(f"rebuild exit={rc}", flush=True)


if __name__ == "__main__":
    main()
