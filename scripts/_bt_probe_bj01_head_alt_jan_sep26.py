# -*- coding: utf-8 -*-
"""整窗探针：双跳 vs 单跳 vs 薄温和跳过 vs 薄头减仓。不改台账/实盘。

默认 1–9 月（与 D 消融同窗）。jobs≈45 workers≈8。
"""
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
os.environ["BT_WORKERS"] = os.environ.get("BT_WORKERS") or "8"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE, MONTHS, MONTH_END  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_head_alt_jan_sep26.json"
WORKERS = max(1, min(9, int(os.environ.get("BT_WORKERS") or 8)))

# name -> (tag, overlays). No rank-double except head1.
KNIVES: list[tuple[str, str, dict]] = [
    (
        "bare",
        "A_bj01_alt_bare",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "",
        },
    ),
    (
        "single",
        "A_bj01_alt_single",
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "",
        },
    ),
    (
        "head1",
        "A_bj01_alt_head1",
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "bj01_thin_mode": "",
        },
    ),
    (
        "mild_thin_skip",
        "A_bj01_alt_mildthin",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
        },
    ),
    (
        "thin_size",
        "A_bj01_alt_thinsize",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "size_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_thin_size_mult": 0.5,
        },
    ),
]


def _csv_ok(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    n = 0
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
            n += 1
    if not last:
        return False
    return str(last.get("日期") or "") == MONTH_END[lab] and n >= 27


def _last_eq_dd(tag: str, lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0.0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    force = str(os.environ.get("BT_FORCE_REFILL") or "").strip() in ("1", "true", "yes")
    jobs = []
    keep_tags: list[str] = []
    for name, tag, kov in KNIVES:
        ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
        ov.update(CORE)
        ov.update(
            {
                "peak_stall_min": 0.0,
                "peak_stall_cap": 0.0,
                "bj01_skip_h1_after_h0_long_div": False,
            }
        )
        ov.update(kov)
        for lab in MONTHS:
            if (not force) and _csv_ok(tag, lab):
                keep_tags.append(f"{tag}/{lab}")
                continue
            p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            jobs.append((tag, "A", lab, ov, "1m"))

    print(
        f"jobs={len(jobs)} workers={min(WORKERS, max(1, len(jobs)))} "
        f"keep={len(keep_tags)} knives={[k[0] for k in KNIVES]} months={MONTHS}",
        flush=True,
    )
    t0 = time.perf_counter()
    if jobs:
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
                j = futs[fut]
                try:
                    r = fut.result()
                except Exception as e:
                    print(f"FAIL {j[0]}/{j[2]} {e}", flush=True)
                    continue
                print(
                    f"done {j[0]}/{j[2]} eq={r.get('equity_end')} err={r.get('error')}",
                    flush=True,
                )

    results: dict[str, dict] = {}
    for name, tag, _kov in KNIVES:
        months: dict[str, dict] = {}
        eqs = []
        for lab in MONTHS:
            p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            if not p.exists():
                months[lab] = {"eq": None, "error": "missing"}
                continue
            eq, dd, end = _last_eq_dd(tag, lab)
            complete = end == MONTH_END[lab]
            months[lab] = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "complete": complete,
            }
            if complete:
                eqs.append(eq)
        results[name] = {
            "tag": tag,
            "months": months,
            "sum_complete": round(sum(eqs), 1) if eqs else None,
            "n_complete": len(eqs),
        }

    head_sum = results["head1"].get("sum_complete")
    delta = {}
    for name, row in results.items():
        if name == "head1":
            continue
        s = row.get("sum_complete")
        if head_sum is not None and s is not None:
            delta[name] = round(s - head_sum, 1)

    payload = {
        "note": (
            "jan-sep26 full-window; replace blind double-skip: "
            "bare/single/head1 vs skip_mild_thin vs size_thin(0.5); "
            "thin policy after dominate (side unchanged)"
        ),
        "hold_gate": "1m",
        "knives": [k[0] for k in KNIVES],
        "results": results,
        "delta_vs_head1_sum": delta,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n=== SUM (complete months) ===", flush=True)
    for name, row in results.items():
        print(name, "sum", row.get("sum_complete"), "n", row.get("n_complete"), flush=True)
        for lab, m in row["months"].items():
            print(f"  {lab} {m}", flush=True)
    print("DELTA vs head1", delta, flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
