# -*- coding: utf-8 -*-
"""探针：act12_exit 叠现基线 fade3（默认关，这里打开）。

多单满12小时最后一根1m：峰∈[1%,2%)且在开仓后首2h；判定收盘≤-6%；
MAE≥6%；峰后未收复峰；最后1小时下跌步≥30。抓 ACT 1/13 形。
只跑 25年1月对照台账 524.7。不改台账/实盘。soft_peak_mae 保持关。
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
OUT = FLOW / "F_probe_bj01_act12_exit_jan25.json"
NOTE = (
    "2026-10-20 act12_exit 叠 fade3 基线（特殊出场模式）。"
    "多：满12h最后1m；峰∈[1%,2%)且首2h内；收盘≤-6%；MAE≥6%；峰后未收复；"
    "最后1h下跌步≥30。只跑 jan25。不改台账/实盘。"
)

MONTHS = ["jan25"]
REF = {"jan25": 524.7}
TAG = "A_bj01_sm_slv06_act12"
FRAC = 0.6
ACT = "ACT-USDT-SWAP"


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
    ov["act12_exit"] = True
    ov["soft_peak_mae_thr"] = 0.0
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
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


def _act_hits(tag: str, lab: str) -> list[dict]:
    p = FLOW / f"F_trades_{tag}_{lab}.json"
    if not p.exists():
        return []
    rows = json.loads(p.read_text(encoding="utf-8"))
    out = []
    for row in rows:
        inst = str(row.get("inst") or "")
        if ACT not in inst:
            continue
        out.append(
            {
                "inst": inst,
                "side": row.get("side"),
                "reason": row.get("reason"),
                "pnl": row.get("pnl"),
                "entry_bj": row.get("entry_bj"),
                "exit_bj": row.get("exit_bj"),
            }
        )
    return out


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
        f"jobs={len(jobs)} workers={workers} knife=act12_exit "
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
                act = _act_hits(tag, lab)
                row = {
                    **le,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                    "n_act12_exit": int(r.get("n_act12_exit") or 0),
                    "n_soft_peak_mae": int(r.get("n_soft_peak_mae") or 0),
                    "n_fade3_exit": int(r.get("n_fade3_exit") or 0),
                    "ledger_eq": REF[lab],
                    "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                    "act_trades": act,
                    "act_act12": any(
                        str(x.get("reason") or "") == "act12_exit" for x in act
                    ),
                }
                by[lab] = row
                print(
                    f"  a12/{lab} eq={row['eq']}({row['dd']}) "
                    f"vs {row['ledger_eq']} d={row['delta']:+.1f} "
                    f"act12={row['n_act12_exit']} sl={row['n_sl']} "
                    f"act_hit={row['act_act12']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL a12/{lab}: {e}", flush=True)

    payload = {
        "note": NOTE,
        "tag": TAG,
        "knife": {"act12_exit": True},
        "rule": [
            "long only",
            "decide = entry_minute + 12h last 1m close",
            "peak in [1%, 2%)",
            "peak within first 2h",
            "decide close <= -6%",
            "MAE >= 6%",
            "no reclaim of peak after it prints",
            "last-hour down steps >= 30",
        ],
        "months": by,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
