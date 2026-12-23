# -*- coding: utf-8 -*-
"""D 打板基线 sm08L：2025-10-01 → 2026-10-01 连续一窗（复利 seed500）。

不按月拆跑；权益跨月复利；每日权益写入 daily CSV。
不改 recommend / 台账。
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
TAG = "A_bj01_sm_cont"
LAB = "oct25sep26"
START = "2025-10-01"
END = "2026-10-01"  # exclusive
OUT = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26.json"
DAILY_OUT = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26_daily.csv"


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    return ov


def main() -> None:
    keep_ms = ovn._ms(START)
    last_ms = ovn._ms(END) - ovn.bt.HOUR_MS
    print(
        f"baseline sm08L continuous {START} .. {END} (excl) "
        f"seed={ovn.EQ0} compound jobs=1 workers=1",
        flush=True,
    )

    _orig_win = ovn._win

    def _win_cont(lab: str):
        if lab == LAB:
            return LAB, START, END
        return _orig_win(lab)

    ovn._win = _win_cont  # type: ignore

    ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    ov = _ov()
    job = (TAG, "A", LAB, ov, "1m")
    r = ovn._run_one(job)

    daily_src = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    rows: list[dict] = []
    if daily_src.exists():
        with daily_src.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        # Stable name next to JSON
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
    # Month-end snapshot (continuous path, not re-seeded)
    by_month: dict[str, dict] = {}
    for d in days:
        day = str(d.get("day") or "")
        if len(day) < 7:
            continue
        ym = day[:7]
        by_month[ym] = {
            "day": day,
            "eq": d["eq"],
            "dd_pct": d["dd_pct"],
        }

    payload = {
        "note": (
            "D sm08L continuous oct25–sep26 compound seed500; "
            "one window (not monthly reseed); recommend/ledger untouched"
        ),
        "parity": {
            "aligned": [
                "universe=full USDT-SWAP 1H panel (BT_SKIP_UNIVERSE_SYNC=1 offline)",
                "compound eq0=500",
                "hold_gate=1m + submin cascade",
                "sm08L FULL stack (mild_thin/carry/h1div/blag/dom2/dd6/hold15/sm08L)",
            ],
            "unaligned": [
                "offline panel (no live tip refresh this run)",
            ],
        },
        "start": START,
        "end_excl": END,
        "tag": TAG,
        "eq_end": round(eq, 1),
        "dd_pct": round(dd, 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
        "n_div_exit": int(r.get("n_div_exit") or 0),
        "pnl": round(eq - 500.0, 1),
        "ret_pct": round((eq / 500.0 - 1.0) * 100.0, 2) if eq else 0.0,
        "n_days": len(days),
        "month_end_eq": by_month,
        "days": days,
        "daily_csv": str(DAILY_OUT if DAILY_OUT.exists() else daily_src),
        "raw": {
            k: r.get(k)
            for k in (
                "equity_end",
                "n_enter",
                "n_sl",
                "n_trail",
                "n_shallow_mae",
                "n_div_exit",
                "error",
            )
            if k in r or r.get(k) is not None
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"eq_end={payload['eq_end']} dd={payload['dd_pct']}% "
        f"pnl={payload['pnl']} ({payload['ret_pct']}%) "
        f"ent={payload['n_enter']} sl={payload['n_sl']} trail={payload['n_trail']} "
        f"days={payload['n_days']}",
        flush=True,
    )
    print("month_end_eq:", flush=True)
    for ym, cell in by_month.items():
        print(f"  {ym} → {cell['day']} eq={cell['eq']} dd={cell['dd_pct']}%", flush=True)
    print(f"wrote {OUT}", flush=True)
    print(f"daily {payload['daily_csv']}", flush=True)


if __name__ == "__main__":
    main()
