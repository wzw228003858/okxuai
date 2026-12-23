# -*- coding: utf-8 -*-
"""t1mf 路径下重试 cshort（carry 只平空，过夜多保留）。不改 recommend/台账。

前置：lblag 弃；nocarry 合计+604 但 May/Jul/Sep 砸、绝对亏月变多、不如基线稳。
刀：flat_bj_carry_1h=True + flat_bj_carry_short_only=True。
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
OUT = FLOW / "F_probe_bj01_sm08L_cshort_t1mf_oct25_sep26.json"
MAX_WORKERS = max(1, min(6, (os.cpu_count() or 4) - 2))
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

REF = {
    "oct25": 784.8,
    "nov25": 345.3,
    "dec25": 636.4,
    "jan26": 1303.7,
    "feb26": 343.5,
    "mar26": 457.1,
    "apr26": 1074.3,
    "may26": 1263.1,
    "jun26": 1502.8,
    "jul26": 612.6,
    "aug26": 476.9,
    "sep26": 574.4,
}

KNIVES: list[tuple[str, str, dict]] = [
    (
        "cshort",
        "A_bj01_t1mf_cshort",
        {"flat_bj_carry_1h": True, "flat_bj_carry_short_only": True},
    ),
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
    fresh = str(os.environ.get("BT_PROBE_FRESH") or "1").strip().lower() in {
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
                row = {**_last_eq(tag, lab), "resumed": True}
                row["d_ref"] = round(row["eq"] - float(REF[lab]), 1)
                by[name][lab] = row
                skipped += 1
                print(f"  SKIP {name}/{lab} eq={row['eq']} d={row['d_ref']}", flush=True)
                continue
            jobs.append((tag, "A", lab, ov, "1m"))

    workers = max(1, min(MAX_WORKERS, len(jobs) or 1))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} skip={skipped} workers={workers} fresh={int(fresh)}", flush=True)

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
                    r = fut.result()
                    row = {
                        **_last_eq(tag, lab),
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                        "n_div_exit": int(r.get("n_div_exit") or 0),
                        "n_bj_carry_1h_flat": int(r.get("n_bj_carry_1h_flat") or 0),
                    }
                    row["d_ref"] = round(row["eq"] - float(REF[lab]), 1)
                    by[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} d={row['d_ref']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                        f"carry={row['n_bj_carry_1h_flat']}",
                        flush=True,
                    )
                except Exception as e:
                    by[name][lab] = {"error": str(e)}
                    print(f"  FAIL {name}/{lab}: {e}", flush=True)

    summary = {}
    ref_sum, ref_ch = _sum_chain([REF[m] for m in MONTHS])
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
            summary[name] = {"error": "incomplete"}
            continue
        s, ch = _sum_chain(eqs)
        d_sum = round(s - ref_sum, 1)
        worst = min(float(by[name][m].get("d_ref") or 0) for m in MONTHS)
        summary[name] = {
            "sum": s,
            "chain": ch,
            "d_sum": d_sum,
            "worst_month_d": worst,
            "eqs": eqs,
            "vs_ref_sum": ref_sum,
            "vs_ref_chain": ref_ch,
        }
        print(
            f"SUM {name}: sum={s} chain={ch} d_sum={d_sum} worst_d={worst} "
            f"(ref sum={ref_sum} chain={ref_ch})",
            flush=True,
        )

    OUT.write_text(
        json.dumps(
            {
                "note": "t1mf retry cshort (carry short-only) oct25–sep26; ref=ledger sm08L",
                "ref": REF,
                "months": MONTHS,
                "knives": {n: {"tag": t, "ov": e} for n, t, e in KNIVES},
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
