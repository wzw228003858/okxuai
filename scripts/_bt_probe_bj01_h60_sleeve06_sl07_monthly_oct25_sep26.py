# -*- coding: utf-8 -*-
"""止损 7% + 保险柜 f=0.6，台账同口径每月重开 500。不改台账/recommend。

账面止损同步为 0.35（5x 下对应价格 7%）。只改 sl 的话，引擎会把止损单按 10% 入账。
"""
from __future__ import annotations

import calendar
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
os.environ.setdefault("BT_WORKERS", "2")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_h60_sleeve06_sl07_monthly_oct25_sep26.json"
NOTE = "h60 + sleeve 0.6 + sl 7% (sl_book_margin 0.35), monthly reseed 500. Ledger untouched."

MONTHS = [
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26",
    "apr26", "may26", "jun26", "jul26", "aug26", "sep26",
]
REF = {
    "oct25": 931.5, "nov25": 373.2, "dec25": 471.0, "jan26": 1303.7,
    "feb26": 492.1, "mar26": 464.0, "apr26": 1261.7, "may26": 1464.1,
    "jun26": 1708.3, "jul26": 612.6, "aug26": 526.4, "sep26": 574.4,
}
TAG = "A_bj01_sm_slv06_sl07"
SLV_TAG = "A_bj01_sm_slv06"
FRAC = 0.6
SL = 0.07
LEVER = 5.0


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
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["sl"] = SL
    ov["sl_book_margin"] = SL * LEVER
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
    assert abs(float(ov["sl"]) - 0.07) < 1e-12
    assert abs(float(ov["sl_book_margin"]) - 0.35) < 1e-12
    return ov


def _last_row(path: Path) -> dict | None:
    if not path.exists():
        return None
    last = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return last


def _last_eq(tag: str, lab: str) -> dict:
    last = _last_row(FLOW / f"F_overnight_{tag}_{lab}_daily.csv")
    assert last, f"{tag}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "eq_trade": round(float(last.get("交易仓权益") or last["已实现权益"]), 1),
        "vault": round(float(last.get("保险柜") or 0), 1),
        "end": last.get("日期"),
    }


def _csv_ok(tag: str, lab: str) -> bool:
    last = _last_row(FLOW / f"F_overnight_{tag}_{lab}_daily.csv")
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _chain(eqs: list[float]) -> float:
    x = 500.0
    for eq in eqs:
        x *= float(eq) / 500.0
    return x


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 2)))


def _sleeve10(lab: str) -> float | None:
    last = _last_row(FLOW / f"F_overnight_{SLV_TAG}_{lab}_daily.csv")
    if not last or str(last.get("日期") or "") != MONTH_END[lab]:
        return None
    return round(float(last["已实现权益"]), 1)


def main() -> None:
    ov = _ov()
    jobs = []
    for lab in MONTHS:
        p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
        jobs.append((TAG, "A", lab, ov, "1m"))
    workers = _workers(len(jobs))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=sleeve06_sl07 "
        f"vs baseline sum={sum(REF.values()):.1f}",
        flush=True,
    )
    by: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(str(r.get("error")))
                if not _csv_ok(tag, lab):
                    raise RuntimeError(
                        f"csv incomplete {tag}/{lab} last={_last_eq(tag, lab).get('end')}"
                    )
                le = _last_eq(tag, lab)
                s10 = _sleeve10(lab)
                row = {
                    **le,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_ct_shape": int(r.get("n_ct_shape") or 0),
                    "base_eq": REF[lab],
                    "delta_base": round(float(le["eq"]) - float(REF[lab]), 1),
                    "sleeve10_eq": s10,
                    "delta_sleeve10": None if s10 is None else round(float(le["eq"]) - s10, 1),
                }
                by[lab] = row
                extra = "" if s10 is None else f" vs_slv10={s10} Δ={row['delta_sleeve10']:+.1f}"
                print(
                    f"  sl07/{lab} eq={row['eq']}({row['dd']}) "
                    f"trade={row['eq_trade']} vault={row['vault']} "
                    f"vs_base={row['base_eq']} Δ={row['delta_base']:+.1f}{extra} "
                    f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL sl07/{lab}: {e}", flush=True)

    done = [lab for lab in MONTHS if by.get(lab, {}).get("eq") is not None]
    summary: dict = {"by_month": by, "done": done, "note": NOTE, "sl": SL, "risk_sleeve_frac": FRAC}
    if done:
        eqs = [float(by[lab]["eq"]) for lab in done]
        summary["sum"] = round(sum(eqs), 1)
        summary["sum_base"] = round(sum(REF[lab] for lab in done), 1)
        summary["sum_delta_base"] = round(summary["sum"] - summary["sum_base"], 1)
        if len(done) == len(MONTHS):
            summary["chain"] = round(_chain(eqs), 1)
            summary["chain_base"] = round(_chain([REF[m] for m in MONTHS]), 1)
        both = [lab for lab in done if by[lab].get("sleeve10_eq") is not None]
        if both:
            summary["sum_sleeve10"] = round(sum(by[lab]["sleeve10_eq"] for lab in both), 1)
            summary["sum_delta_sleeve10"] = round(
                sum(by[lab]["eq"] for lab in both) - summary["sum_sleeve10"], 1
            )
        print(
            f"== sl07 sum={summary.get('sum')} Δbase={summary.get('sum_delta_base'):+.1f} "
            f"chain={summary.get('chain')} done={len(done)}/{len(MONTHS)}",
            flush=True,
        )
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
