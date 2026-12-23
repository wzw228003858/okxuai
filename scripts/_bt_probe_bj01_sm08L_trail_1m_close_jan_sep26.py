# -*- coding: utf-8 -*-
"""sm08L 出场探针：移动止损改回一分钟收盘改单。不改 recommend/台账。

改单后收盘已穿过新止损 → 按该收盘价平（含出场滑点）。
没收穿 → 止损留着，下一根继续走。
之后影线碰到挂着的止损 → 按止损价平；开盘已穿过 → 按开盘价平。
窗：台账有数的 26年1–9月。种子 500 复利。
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
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_sm08L_trail_1m_f_jan_sep26.json"
# Full-universe panel plus the live D process: stay under the usual 16.
MAX_WORKERS = max(1, min(6, (os.cpu_count() or 4) - 2))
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

REF = {
    "jan26": 1796.9,
    "feb26": 369.3,
    "mar26": 342.3,
    "apr26": 894.0,
    "may26": 1208.5,
    "jun26": 1516.6,
    "jul26": 633.8,
    "aug26": 452.2,
    "sep26": 597.2,
}

KNIVES: list[tuple[str, str, dict]] = [
    ("t1mf", "A_bj01_sm_t1mf", {"trail_1m_close": True}),
]


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(extra)
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    return ov


def _last_eq(tag: str, lab: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{tag}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
    }


def _sum_chain(eqs: list[float]) -> tuple[float, float]:
    s = sum(eqs)
    ch = 500.0
    for e in eqs:
        ch *= float(e) / 500.0
    return round(s, 1), round(ch, 1)


def _daily_done(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.is_file() or p.stat().st_size < 32:
        return False
    try:
        _last_eq(tag, lab)
        return True
    except Exception:
        return False


def main() -> None:
    fresh = str(os.environ.get("BT_PROBE_FRESH") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    jobs = []
    by: dict[str, dict[str, dict]] = {n: {} for n, _, _ in KNIVES}
    tag_to_name = {t: n for n, t, _ in KNIVES}
    skipped = 0
    for name, tag, extra in KNIVES:
        ov = _ov(extra)
        for lab in MONTHS:
            daily = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            if fresh:
                try:
                    daily.unlink(missing_ok=True)
                except Exception:
                    pass
            elif _daily_done(tag, lab):
                by[name][lab] = _last_eq(tag, lab)
                ref = REF.get(lab)
                if ref is not None:
                    by[name][lab]["d_ref"] = round(by[name][lab]["eq"] - float(ref), 1)
                skipped += 1
                print(
                    f"  SKIP {name}/{lab} eq={by[name][lab]['eq']} d={by[name][lab].get('d_ref')}",
                    flush=True,
                )
                continue
            jobs.append((tag, "A", lab, ov, "1m"))
    workers = (
        max(1, min(MAX_WORKERS, len(jobs), int(os.environ.get("BT_WORKERS") or MAX_WORKERS)))
        if jobs
        else 1
    )
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} skip={skipped} workers={workers} fresh={int(fresh)}",
        flush=True,
    )
    if jobs:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                tag, _b, lab, _ovk, _p = futs[fut]
                name = tag_to_name[tag]
                try:
                    fut.result()
                    row = _last_eq(tag, lab)
                    ref = REF.get(lab)
                    if ref is not None:
                        row["d_ref"] = round(row["eq"] - float(ref), 1)
                    by[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} dd={row['dd']} d={row.get('d_ref')}",
                        flush=True,
                    )
                except Exception as e:
                    by[name][lab] = {"error": str(e)}
                    print(f"  FAIL {name}/{lab}: {e}", flush=True)
    summary = {}
    for name, _tag, _ex in KNIVES:
        eqs = []
        ok = True
        for lab in MONTHS:
            cell = by[name].get(lab) or {}
            if cell.get("eq") is None:
                ok = False
                break
            eqs.append(float(cell["eq"]))
        if not ok:
            summary[name] = {"error": "incomplete", "have": list(by[name])}
            continue
        s, ch = _sum_chain(eqs)
        d_sum = round(s - sum(REF[m] for m in MONTHS), 1)
        worst = min(by[name][m].get("d_ref") or 0 for m in MONTHS)
        summary[name] = {
            "sum": s,
            "chain": ch,
            "d_sum": d_sum,
            "worst_month_d": worst,
            "eqs": [by[name][m]["eq"] for m in MONTHS],
            "ref_sum": round(sum(REF[m] for m in MONTHS), 1),
        }
        print(
            f"SUM {name}: sum={s} chain={ch} d_sum={d_sum} worst_d={worst}",
            flush=True,
        )
    OUT.write_text(
        json.dumps(
            {
                "note": "trail_1m_close：秒K高低点不在该分钟1m高低点内则丢掉该档。对照台账秒级 sm08L jan-sep26。假平线那版 t1mv 不作数。",
                "ref": REF,
                "months": MONTHS,
                "by": by,
                "summary": summary,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
