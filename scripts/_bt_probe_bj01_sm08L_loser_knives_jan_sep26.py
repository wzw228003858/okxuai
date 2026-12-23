# -*- coding: utf-8 -*-
"""sm08L 全窗亏单刀（jan–sep26）。不改 recommend/台账。

诊断见 F_diag_bj01_sm08L_all_losers_jan_sep26.json：
  赢 = trail|long+short ≈ +15867；亏主桶 sl|long / shallow_mae|long / div_exit|long。
  绿月 losePnL 更大。禁拧 trail；禁躲亏缩仓。

刀（叠基线）：
  base   — 现网 sm08L
  lblag  — blag 只挡多（entry_btc_lag_long_only）
  sm07L  — 浅MAE 8%→7%（更早砍死多）
  sm09L  — 浅MAE 8%→9%（少砍一点）
  smcap15— peak_cap 1%→1.5%（已抬峰到1–1.5%的不浅砍）
  lead03 — div_entry_max_lead 5%→3%（少追）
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
OUT = FLOW / "F_probe_bj01_sm08L_loser_knives_jan_sep26.json"
MAX_WORKERS = max(1, min(8, (os.cpu_count() or 4) - 2))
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

# Ledger living (parity rerun 2026-10-07)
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
    ("base", "A_bj01_lk_base", {}),
    (
        "lblag",
        "A_bj01_lk_lblag",
        {"entry_btc_lag_long_only": True},
    ),
    (
        "sm07L",
        "A_bj01_lk_sm07L",
        {"shallow_mae_thr": 0.07, "shallow_mae_peak_cap": 0.01, "shallow_mae_long_only": True},
    ),
    (
        "sm09L",
        "A_bj01_lk_sm09L",
        {"shallow_mae_thr": 0.09, "shallow_mae_peak_cap": 0.01, "shallow_mae_long_only": True},
    ),
    (
        "smcap15",
        "A_bj01_lk_smcap15",
        {"shallow_mae_thr": 0.08, "shallow_mae_peak_cap": 0.015, "shallow_mae_long_only": True},
    ),
    (
        "lead03",
        "A_bj01_lk_lead03",
        {"div_entry_max_lead": 0.03},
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


def _row_from_csv(tag: str, lab: str) -> dict:
    row = {**_last_eq(tag, lab), "n_enter": 0, "n_sl": 0, "n_trail": 0, "n_shallow_mae": 0, "n_div_exit": 0, "resumed": True}
    ref = REF.get(lab)
    if ref is not None:
        row["d_ref"] = round(row["eq"] - float(ref), 1)
    return row


def main() -> None:
    # BT_PROBE_FRESH=1 → wipe CSVs and re-run all; default = resume (keep done months).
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
            trades = FLOW / f"F_trades_{tag}_{lab}.json"
            if fresh:
                for p in (daily, trades):
                    try:
                        p.unlink(missing_ok=True)
                    except Exception:
                        pass
            elif _daily_done(tag, lab):
                by[name][lab] = _row_from_csv(tag, lab)
                skipped += 1
                print(
                    f"  SKIP {name}/{lab} eq={by[name][lab]['eq']} d={by[name][lab].get('d_ref')} (resume)",
                    flush=True,
                )
                continue
            jobs.append((tag, "A", lab, ov, "1m"))
    workers = max(1, min(MAX_WORKERS, len(jobs), int(os.environ.get("BT_WORKERS") or 8))) if jobs else 1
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
                    r = fut.result()
                    row = {
                        **_last_eq(tag, lab),
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                        "n_div_exit": int(r.get("n_div_exit") or 0),
                    }
                    ref = REF.get(lab)
                    if ref is not None:
                        row["d_ref"] = round(row["eq"] - float(ref), 1)
                    by[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} d={row.get('d_ref')} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                        f"sm={row['n_shallow_mae']}",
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
            summary[name] = {"error": "incomplete"}
            continue
        s, ch = _sum_chain(eqs)
        d_sum = round(s - sum(REF[m] for m in MONTHS), 1)
        worst = min((by[name][m].get("d_ref") or 0) for m in MONTHS)
        summary[name] = {
            "sum": s,
            "chain": ch,
            "d_sum": d_sum,
            "worst_month_d": worst,
            "eqs": [by[name][m]["eq"] for m in MONTHS],
        }
        print(
            f"SUM {name}: sum={s} chain={ch} d_sum={d_sum} worst_d={worst}",
            flush=True,
        )

    OUT.write_text(
        json.dumps(
            {
                "note": "sm08L loser knives jan–sep26; win=trail; target long SL/div/sm",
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
