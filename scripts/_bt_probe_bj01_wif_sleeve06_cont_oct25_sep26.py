# -*- coding: utf-8 -*-
"""D 现基线 wif 连续窗 + 风险仓比例制 f=0.6。

栈 = act10 全栈 + wif_exit（种子两段磨）。种子 500，2025-10-01→2026-10-01 不按月重开。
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
TAG = "A_bj01_wif_slv06"
LAB = "oct25sep26"
START = "2025-10-01"
END = "2026-10-01"
FRAC = 0.6
OUT = FLOW / "F_probe_bj01_wif_sleeve06_cont_oct25_sep26.json"
DAILY_OUT = FLOW / "F_probe_bj01_wif_sleeve06_cont_oct25_sep26_daily.csv"
REF_SLEEVE = FLOW / "F_probe_bj01_h60_sleeve06_cont_oct25_sep26.json"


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
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
    ov["act10_exit"] = True
    ov["wif_exit"] = True
    ov["soft_peak_mae_thr"] = 0.0
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
    return ov


def main() -> None:
    keep_ms = ovn._ms(START)
    last_ms = ovn._ms(END) - ovn.bt.HOUR_MS
    print(
        f"wif sleeve f={FRAC} continuous {START} .. {END} (excl) "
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
    eq_total = float(
        last.get("已实现权益")
        or r.get("equity_end_realized")
        or r.get("equity_end")
        or 0
    )
    vault = float(last.get("保险柜") or r.get("vault_end") or 0)
    trade = float(last.get("交易仓权益") or r.get("equity_end_trade") or 0)
    dd = float(last.get("累计最大回撤%") or 0)

    days = []
    for row in rows:
        days.append(
            {
                "day": row.get("日期"),
                "eq_total": round(float(row.get("已实现权益") or 0), 1),
                "eq_trade": round(float(row.get("交易仓权益") or 0), 1)
                if row.get("交易仓权益") not in (None, "")
                else None,
                "vault": round(float(row.get("保险柜") or 0), 1)
                if row.get("保险柜") not in (None, "")
                else None,
                "pnl": round(float(row.get("当日盈亏") or 0), 1),
                "ret_pct": round(float(row.get("当日收益率%") or 0), 2),
                "dd_pct": round(float(row.get("累计最大回撤%") or 0), 2),
                "ent": int(float(row.get("当日开仓") or 0)),
                "trail": int(float(row.get("当日移动止损") or 0)),
                "sl": int(float(row.get("当日止损") or 0)),
            }
        )

    by_month: dict[str, dict] = {}
    for d in days:
        day = str(d.get("day") or "")
        if len(day) >= 7:
            by_month[day[:7]] = {
                "day": day,
                "eq_total": d["eq_total"],
                "eq_trade": d.get("eq_trade"),
                "vault": d.get("vault"),
                "dd_pct": d["dd_pct"],
            }

    ref = {}
    if REF_SLEEVE.exists():
        ref = json.loads(REF_SLEEVE.read_text(encoding="utf-8"))

    payload = {
        "note": (
            f"D wif baseline continuous + risk_sleeve_frac={FRAC} "
            "(trade=seed+f×(total−seed); refill to target only); "
            "stack=act10+wif_exit seed two-phase"
        ),
        "parity": {
            "aligned": [
                "wif FULL stack (act10 + wif seed two-phase)",
                "compound seed500",
                "risk sleeve f=0.6",
                "hold_gate=1m + submin",
                "true path re-sim (sizing uses trade sleeve)",
            ],
            "unaligned": ["offline panel BT_SKIP_UNIVERSE_SYNC=1"],
        },
        "start": START,
        "end_excl": END,
        "risk_sleeve_frac": FRAC,
        "eq_total_end": round(eq_total, 1),
        "eq_trade_end": round(trade, 1),
        "vault_end": round(vault, 1),
        "dd_pct": round(dd, 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_wif_exit": int(r.get("n_wif_exit") or 0),
        "n_risk_sleeve_bank": int(r.get("n_risk_sleeve_bank") or 0),
        "n_risk_sleeve_refill": int(r.get("n_risk_sleeve_refill") or 0),
        "vs_prior_h60_sleeve": {
            "ref_eq_total_end": ref.get("eq_total_end"),
            "ref_dd_pct": ref.get("dd_pct"),
            "delta_eq": round(eq_total - float(ref.get("eq_total_end") or 0), 1)
            if ref.get("eq_total_end") is not None
            else None,
            "delta_dd_pp": round(dd - float(ref.get("dd_pct") or 0), 2)
            if ref.get("dd_pct") is not None
            else None,
        },
        "month_end": by_month,
        "n_days": len(days),
        "days": days,
        "daily_csv": str(DAILY_OUT if DAILY_OUT.exists() else daily_src),
        "raw": {
            k: r.get(k)
            for k in (
                "equity_end",
                "equity_end_trade",
                "vault_end",
                "n_enter",
                "n_sl",
                "n_trail",
                "n_wif_exit",
                "error",
            )
            if k in r or r.get(k) is not None
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"OUT total={payload['eq_total_end']} trade={payload['eq_trade_end']} "
        f"vault={payload['vault_end']} dd={payload['dd_pct']}% "
        f"ent={payload['n_enter']} wif={payload['n_wif_exit']} "
        f"vs_old_h60_sleeve_eqΔ={payload['vs_prior_h60_sleeve']['delta_eq']}",
        flush=True,
    )
    for ym, cell in by_month.items():
        print(
            f"  {ym} total={cell['eq_total']} trade={cell.get('eq_trade')} "
            f"vault={cell.get('vault')} dd={cell['dd_pct']}%",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
