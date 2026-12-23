# -*- coding: utf-8 -*-
"""D 打板基线 sm08L t1mf：2026-10-01 → 今天（BJ）。不改 recommend/台账。"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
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

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_t1mf_oct26mtd"
OUT = FLOW / "F_probe_bj01_sm08L_t1mf_oct26_mtd.json"
LAB = "oct26"


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = False
    ov["stop_at_min_eq"] = False
    return ov


def main() -> None:
    now = datetime.now(BJ)
    # Full days through today (end exclusive = tomorrow 00:00 BJ).
    start = "2026-10-01"
    end = (now.date() + timedelta(days=1)).isoformat()
    keep_ms = ovn._ms(start)
    last_ms = ovn._ms(end) - ovn.bt.HOUR_MS
    print(
        f"baseline sm08L t1mf MTD {start} .. {end} (excl) now={now.strftime('%Y-%m-%d %H:%M')}",
        flush=True,
    )
    print("jobs=1 workers=1", flush=True)

    # Patch window so overnight daily CSV uses our end, not full oct26 month.
    _orig_win = ovn._win

    def _win_mtd(lab: str):
        if lab == LAB:
            return LAB, start, end
        return _orig_win(lab)

    ovn._win = _win_mtd  # type: ignore

    ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    ov = _ov()
    job = (TAG, "A", LAB, ov, "1m")
    r = ovn._run_one(job)

    daily = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    rows = []
    if daily.exists():
        with daily.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    last = rows[-1] if rows else {}
    eq = float(last.get("已实现权益") or r.get("equity_end") or 0)
    dd = float(last.get("累计最大回撤%") or 0)
    days = [
        {
            "day": row.get("日期"),
            "eq": round(float(row["已实现权益"]), 1),
            "pnl": round(float(row.get("当日盈亏") or 0), 1),
            "ret_pct": round(float(row.get("当日收益率%") or 0), 2),
            "ent": int(float(row.get("当日开仓") or 0)),
            "trail": int(float(row.get("当日移动止损") or 0)),
            "sl": int(float(row.get("当日止损") or 0)),
        }
        for row in rows
    ]
    payload = {
        "note": "D sm08L t1mf baseline Oct2026 MTD compound seed500; recommend untouched",
        "start": start,
        "end_excl": end,
        "asof_bj": now.strftime("%Y-%m-%d %H:%M"),
        "tag": TAG,
        "eq_end": round(eq, 1),
        "dd_pct": round(dd, 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
        "pnl": round(eq - 500.0, 1),
        "ret_pct": round((eq / 500.0 - 1.0) * 100.0, 2),
        "days": days,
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
        f"ent={payload['n_enter']} sl={payload['n_sl']} trail={payload['n_trail']}",
        flush=True,
    )
    for d in days:
        print(
            f"  {d['day']} eq={d['eq']} pnl={d['pnl']:+.1f} "
            f"ent={d['ent']} trail={d['trail']} sl={d['sl']}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
