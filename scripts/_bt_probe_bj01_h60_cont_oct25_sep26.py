# -*- coding: utf-8 -*-
"""D 现基线 h60：2025-10-01 → 2026-10-01 连续一窗，全复利，无保险柜。

不按月拆跑。不改 recommend / 台账。
"""
from __future__ import annotations

import csv
import json
import os
import sys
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
TAG = "A_bj01_h60_cont"
LAB = "oct25sep26"
START = "2025-10-01"
END = "2026-10-01"
OUT = FLOW / "F_probe_bj01_h60_cont_oct25_sep26.json"
DAILY_OUT = FLOW / "F_probe_bj01_h60_cont_oct25_sep26_daily.csv"
REF_SLEEVE = FLOW / "F_probe_bj01_h60_sleeve06_cont_oct25_sep26.json"


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = 0.0
    ov["risk_sleeve_seed"] = 0.0
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
    assert int(ov.get("ct_shape_min") or 0) == 30
    assert float(ov.get("risk_sleeve_frac") or 0) == 0.0
    return ov


def main() -> None:
    keep_ms = ovn._ms(START)
    last_ms = ovn._ms(END) - ovn.bt.HOUR_MS
    print(
        f"h60 baseline continuous no sleeve {START} .. {END} (excl) "
        f"seed={ovn.EQ0} jobs=1 workers=1",
        flush=True,
    )

    _orig_win = ovn._win

    def _win_cont(lab: str):
        if lab == LAB:
            return LAB, START, END
        return _orig_win(lab)

    ovn._win = _win_cont  # type: ignore

    ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    r = ovn._run_one((TAG, "A", LAB, _ov(), "1m"))

    daily_src = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    rows: list[dict] = []
    if daily_src.exists():
        with daily_src.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        DAILY_OUT.write_bytes(daily_src.read_bytes())

    last = rows[-1] if rows else {}
    eq = float(last.get("已实现权益") or r.get("equity_end") or 0)
    dd = float(last.get("累计最大回撤%") or 0)
    days = [
        {
            "day": row.get("日期"),
            "eq": round(float(row["已实现权益"]), 1),
            "pnl": round(float(row.get("当日盈亏") or 0), 1),
            "ret_pct": round(float(row.get("当日收益率%") or 0), 2),
            "dd_pct": round(float(row.get("累计最大回撤%") or 0), 2),
            "ent": int(float(row.get("当日开仓") or 0)),
            "trail": int(float(row.get("当日移动止损") or 0)),
            "sl": int(float(row.get("当日止损") or 0)),
        }
        for row in rows
    ]
    by_month: dict[str, dict] = {}
    for d in days:
        day = str(d.get("day") or "")
        if len(day) >= 7:
            by_month[day[:7]] = {
                "day": day,
                "eq": d["eq"],
                "dd_pct": d["dd_pct"],
            }

    ref = {}
    if REF_SLEEVE.exists():
        ref = json.loads(REF_SLEEVE.read_text(encoding="utf-8"))

    payload = {
        "note": (
            "D h60 baseline continuous oct25–sep26 compound seed500; "
            "no risk sleeve; one window; recommend/ledger untouched"
        ),
        "parity": {
            "aligned": [
                "h60 FULL stack (ct_shape hold<60min)",
                "compound eq0=500",
                "risk_sleeve_frac=0",
                "hold_gate=1m + submin",
            ],
            "unaligned": ["offline panel BT_SKIP_UNIVERSE_SYNC=1"],
        },
        "start": START,
        "end_excl": END,
        "tag": TAG,
        "eq_end": round(eq, 1),
        "dd_pct": round(dd, 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_ct_shape": int(r.get("n_ct_shape") or 0),
        "pnl": round(eq - 500.0, 1),
        "ret_pct": round((eq / 500.0 - 1.0) * 100.0, 2) if eq else 0.0,
        "n_days": len(days),
        "vs_h60_sleeve": {
            "ref_eq_total_end": ref.get("eq_total_end"),
            "ref_dd_pct": ref.get("dd_pct"),
            "delta_eq": round(eq - float(ref.get("eq_total_end") or 0), 1)
            if ref.get("eq_total_end") is not None
            else None,
        },
        "month_end_eq": by_month,
        "days": days,
        "daily_csv": str(DAILY_OUT if DAILY_OUT.exists() else daily_src),
        "raw": {
            k: r.get(k)
            for k in ("equity_end", "n_enter", "n_sl", "n_trail", "n_ct_shape", "error")
            if k in r or r.get(k) is not None
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"eq_end={payload['eq_end']} dd={payload['dd_pct']}% "
        f"ent={payload['n_enter']} sl={payload['n_sl']} trail={payload['n_trail']} "
        f"vs_sleeve_Δ={payload['vs_h60_sleeve']['delta_eq']}",
        flush=True,
    )
    for ym, cell in by_month.items():
        print(f"  {ym} eq={cell['eq']} dd={cell['dd_pct']}%", flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
