# -*- coding: utf-8 -*-
"""探针：wif_exit 叠现基线 act10（默认关，这里打开）。

特殊出场（过程判定）：持仓≥60m 且峰仍 <0.5% 且全程 MAE≥6% 且
  首小时 MAE≥2% 且当根仍红 且从未收复 → 当根平。峰≥0.5% 或曾收复作废。
设计种子：WIF 2025-01-01。只跑 jan25 对照台账 616.5。不改台账/实盘。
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
os.environ.setdefault("BT_WORKERS", "2")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_wif_exit_jan25.json"
NOTE = (
    "2026-10-21 wif_exit 收紧：持仓≥60m+峰<0.5%+MAE≥6%+首小时MAE≥2%"
    "+仍红+未收复→当根平（防 SUI/VIRTUAL 浅砸误杀）。种子 WIF 2025-01-01。"
    "只跑 jan25。不改台账/实盘。"
)

MONTHS = ["jan25"]
REF = {"jan25": 616.5}
TAG = "A_bj01_sm_slv06_wif"
FRAC = 0.6
WIF = "WIF-USDT-SWAP"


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


def _wif_hits(tag: str, lab: str) -> list[dict]:
    p = FLOW / f"F_trades_{tag}_{lab}.json"
    if not p.exists():
        return []
    focus = []
    for row in json.loads(p.read_text(encoding="utf-8")):
        if str(row.get("reason") or "") == "wif_exit" or (
            WIF in str(row.get("inst") or "")
            and str(row.get("day") or "") == "2025-01-01"
        ):
            focus.append(
                {
                    "inst": row.get("inst"),
                    "side": row.get("side"),
                    "reason": row.get("reason"),
                    "pnl": row.get("pnl"),
                    "entry_bj": row.get("entry_bj"),
                    "exit_bj": row.get("exit_bj"),
                }
            )
    return focus


def main() -> None:
    ov = _ov()
    jobs = []
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            if p.exists():
                p.unlink()
        jobs.append((TAG, "A", lab, ov, "1m"))

    workers = max(1, min(2, len(jobs)))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=wif_exit "
        f"vs ledger jan25={REF['jan25']}",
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
                focus = _wif_hits(tag, lab)
                wif_exits = [
                    x for x in focus if str(x.get("reason") or "") == "wif_exit"
                ]
                seed = [
                    x
                    for x in focus
                    if WIF in str(x.get("inst") or "")
                    and str(x.get("entry_bj") or "").startswith("2025-01-01")
                ]
                row = {
                    **le,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_wif_exit": int(r.get("n_wif_exit") or 0),
                    "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                    "ledger_eq": REF[lab],
                    "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                    "wif_exit_trades": wif_exits,
                    "seed_wif_0101": seed,
                    "seed_hit": any(
                        str(x.get("reason") or "") == "wif_exit" for x in seed
                    ),
                }
                by[lab] = row
                print(
                    f"  wif/{lab} eq={row['eq']}({row['dd']}) "
                    f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                    f"wif_exit={row['n_wif_exit']} sm={row['n_shallow_mae']} "
                    f"seed_hit={row['seed_hit']}",
                    flush=True,
                )
                for x in seed:
                    print(
                        f"    seed {x.get('entry_bj')}->{x.get('exit_bj')} "
                        f"{x.get('reason')} pnl={x.get('pnl')}",
                        flush=True,
                    )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL wif/{lab}: {e}", flush=True)

    payload = {
        "note": NOTE,
        "tag": TAG,
        "knife": {"wif_exit": True},
        "rule": [
            "long only",
            "process: first closed 1m where all match (no fixed decide)",
            "hold >= 60m",
            "peak still < 0.5%",
            "path MAE >= 6%",
            "first-hour MAE >= 2%",
            "current close still red vs entry",
            "never reclaimed; peak>=0.5% or reclaim -> dead",
        ],
        "seed": "WIF 2025-01-01",
        "months": by,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
