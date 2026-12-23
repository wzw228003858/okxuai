# -*- coding: utf-8 -*-
"""探针：pnut_exit v2 叠现网 aave 基线，全窗 jan25–sep26。

规则：首2h软峰≥1%且首触1%≤15m；峰<3%；mae≥3%后收盘曾>−2%；
首次mae≥5% hold≥600 仍红→市价平。对照台账打板基线。不改实盘 recommend。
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
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_pnut_exit_jan25_sep26.json"
NOTE = (
    "2026-10-24 pnut_exit v2 全窗探针：叠现网 aave+h60omit+aixbt+vh/park4/fade3/"
    "act10/wif。jan25–sep26 月重开500+保险柜0.6。不改 recommend。"
)

MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]

# 对照：台账打板基线 bj01_aave（2026-10-23 换锚）
REF = {
    "jan25": 1054.6,
    "feb25": 810.9,
    "mar25": 303.5,
    "apr25": 875.2,
    "may25": 519.3,
    "jun25": 677.2,
    "jul25": 1592.8,
    "aug25": 280.2,
    "sep25": 465.9,
    "oct25": 921.2,
    "nov25": 467.9,
    "dec25": 661.0,
    "jan26": 1512.0,
    "feb26": 465.8,
    "mar26": 582.2,
    "apr26": 1240.1,
    "may26": 1436.4,
    "jun26": 1520.4,
    "jul26": 812.1,
    "aug26": 442.2,
    "sep26": 709.5,
}

TAG = "A_bj01_sm_slv06_pnut"
FRAC = 0.6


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
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
    ov["act10_exit"] = True
    ov["wif_exit"] = True
    ov["aave_exit"] = True
    ov["aixbt_exit"] = True
    ov["pnut_exit"] = True
    ov["ct_shape_min_peak"] = 0.002
    ov["ct_shape_min_hold_min"] = 40.0
    ov["soft_peak_mae_thr"] = 0.0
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
        "eq_trade": round(float(last.get("交易仓权益") or last["已实现权益"]), 1),
        "vault": round(float(last.get("保险柜") or 0), 1),
        "end": last.get("日期"),
    }


def _csv_ok(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _pnut_trades(tag: str, lab: str) -> list[dict]:
    p = FLOW / f"F_trades_{tag}_{lab}.json"
    if not p.exists():
        return []
    out = []
    for row in json.loads(p.read_text(encoding="utf-8")):
        if str(row.get("reason") or "") != "pnut_exit":
            continue
        out.append(
            {
                "inst": row.get("inst"),
                "side": row.get("side"),
                "pnl": row.get("pnl"),
                "entry_bj": row.get("entry_bj"),
                "exit_bj": row.get("exit_bj"),
            }
        )
    return out


def _chain(eqs: list[float]) -> float:
    x = 500.0
    for eq in eqs:
        x *= float(eq) / 500.0
    return x


def _workers(n_jobs: int) -> int:
    n = os.cpu_count() or 8
    cap = max(1, min(16, n - 2))
    return max(1, min(cap, n_jobs, int(os.environ.get("BT_WORKERS") or 4)))


def _row_from_disk(tag: str, lab: str, r: dict | None = None) -> dict:
    le = _last_eq(tag, lab)
    hits = _pnut_trades(tag, lab)
    r = r or {}
    n_pnut = int(r.get("n_pnut_exit") or len(hits))
    return {
        **le,
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_pnut_exit": n_pnut,
        "n_aave_exit": int(r.get("n_aave_exit") or 0),
        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
        "ledger_eq": REF[lab],
        "delta": round(float(le["eq"]) - float(REF[lab]), 1),
        "pnut_exit_trades": hits,
    }


def main() -> None:
    resume = os.environ.get("BT_RESUME", "1") != "0"
    ov = _ov()
    assert bool(ov.get("pnut_exit"))
    assert bool(ov.get("aave_exit"))
    jobs = []
    by: dict[str, dict] = {}
    for lab in MONTHS:
        if resume and _csv_ok(TAG, lab):
            row = _row_from_disk(TAG, lab)
            by[lab] = row
            print(
                f"  KEEP pnut/{lab} eq={row['eq']}({row['dd']}) "
                f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                f"pnut_exit={row['n_pnut_exit']}",
                flush=True,
            )
            continue
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        jobs.append((TAG, "A", lab, ov, "1m"))

    workers = _workers(len(jobs)) if jobs else 0
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=pnut_exit_v2 "
        f"kept={len(by)} vs ledger sum={sum(REF.values()):.1f}",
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
                try:
                    r = fut.result()
                    if r.get("error"):
                        raise RuntimeError(str(r.get("error")))
                    if not _csv_ok(tag, lab):
                        raise RuntimeError(
                            f"csv incomplete {tag}/{lab} "
                            f"last={_last_eq(tag, lab).get('end')}"
                        )
                    row = _row_from_disk(tag, lab, r)
                    by[lab] = row
                    print(
                        f"  pnut/{lab} eq={row['eq']}({row['dd']}) "
                        f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                        f"pnut_exit={row['n_pnut_exit']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL pnut/{lab}: {e}", flush=True)

    eqs = []
    deltas = []
    n_pnut_total = 0
    all_hits: list[dict] = []
    for lab in MONTHS:
        row = by.get(lab) or {}
        if "error" in row or "eq" not in row:
            continue
        eqs.append(float(row["eq"]))
        deltas.append(float(row["delta"]))
        n_pnut_total += int(row.get("n_pnut_exit") or 0)
        for h in row.get("pnut_exit_trades") or []:
            all_hits.append({"lab": lab, **h})

    summary = {
        "note": NOTE,
        "tag": TAG,
        "rule": [
            "soft peak >=1% in first 2h",
            "first reach 1% hold_m <= 15",
            "peak always < 3% (cancel if >=3%)",
            "after mae>=3%, close once > -2% (ease)",
            "first mae>=5% hold_m >= 600",
            "close still red → market flat",
            "do NOT cancel on reclaim-to-entry",
        ],
        "n_ok": len(eqs),
        "n_pnut_exit_total": n_pnut_total,
        "sum_eq": round(sum(eqs), 1) if eqs else None,
        "sum_ledger": round(sum(REF[m] for m in MONTHS), 1),
        "sum_delta": round(sum(deltas), 1) if deltas else None,
        "chain": round(_chain(eqs), 1) if len(eqs) == len(MONTHS) else None,
        "chain_ledger": round(_chain([REF[m] for m in MONTHS]), 1),
        "worst_delta": round(min(deltas), 1) if deltas else None,
        "by_lab": by,
        "all_pnut_exits": all_hits,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"OUT {OUT} ok={summary['n_ok']}/{len(MONTHS)} "
        f"pnut_exit_total={n_pnut_total} "
        f"sum={summary['sum_eq']} vs {summary['sum_ledger']} "
        f"d={summary['sum_delta']} chain={summary['chain']} "
        f"worst={summary['worst_delta']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
