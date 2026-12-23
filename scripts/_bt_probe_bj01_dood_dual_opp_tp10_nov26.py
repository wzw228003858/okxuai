# -*- coding: utf-8 -*-
"""探针：dood + 双向同币 + 固定止盈 10%（触及即平，关 trail / confirm）。

窗：2026-11-01 → 2026-11-13（对齐 dual 探针）。SL 仍基线 10%。
对照：F_probe_bj01_dood_dual_opp_nov26.json（双向无固定 TP）。
不改台账/实盘。
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

BJ = timezone(timedelta(hours=8))
START = "2026-11-01"
END_INCLUSIVE = "2026-11-13"
END = (
    datetime.strptime(END_INCLUSIVE, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
).strftime("%Y-%m-%d")
TODAY = END_INCLUSIVE
LAB = "nov26_dual_tp10"
TAG = "A_bj01_sm_slv06_dood_dual_tp10"
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_dood_dual_opp_tp10_nov26.json"
REF_DUAL = FLOW / "F_probe_bj01_dood_dual_opp_nov26.json"
REF_BASE = FLOW / "F_probe_bj01_dood_nov26_to_today_daily.json"
FRAC = 0.6
TP = 0.10
SL = 0.10
LEVER = 5.0


def _ov() -> dict:
    import _overnight_ac_opt_loop as ovn
    from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL
    from _bt_probe_bj01_strip_ablation import CORE
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec

    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["eod_flat"] = False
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
    ov["fart_exit"] = True
    ov["bera_exit"] = True
    ov["cap_exit"] = True
    ov["dood_exit"] = True
    ov["ct_shape_min_peak"] = 0.002
    ov["ct_shape_min_hold_min"] = 40.0
    ov["soft_peak_mae_thr"] = 0.0
    ov["entry_dual_opposite"] = True
    # 固定止盈 10%：IntraBar first_touch 触及即平；关 trail / 1m confirm
    ov["tp"] = TP
    ov["sl"] = SL
    ov["sl_book_margin"] = SL * LEVER
    ov["trail_arm"] = 0.0
    ov["trail_gap"] = 0.0
    ov["day_green_trail_arm"] = 0.0
    ov["day_green_trail_gap"] = 0.0
    ov["trail_confirm_sec"] = 0.0
    ov["trail_confirm_1m"] = 0
    ov["trail_1m_close"] = False
    return ov


def _summarize_daily(path: Path) -> list[dict]:
    rows: list[dict] = []
    prev_eq: float | None = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            day = str(row.get("日期") or "")
            eq = float(row.get("已实现权益") or 0)
            trade = float(row.get("交易仓权益") or eq)
            vault = float(row.get("保险柜") or 0)
            dd = float(row.get("累计最大回撤%") or 0)
            day_pnl = None if prev_eq is None else round(eq - prev_eq, 2)
            day_ret = (
                None
                if prev_eq is None or prev_eq <= 0
                else round((eq / prev_eq - 1.0) * 100.0, 2)
            )
            rows.append(
                {
                    "date": day,
                    "eq": round(eq, 2),
                    "eq_trade": round(trade, 2),
                    "vault": round(vault, 2),
                    "day_pnl": day_pnl,
                    "day_ret_pct": day_ret,
                    "dd_pct": round(dd, 2),
                }
            )
            prev_eq = eq
    return rows


def main() -> None:
    import _overnight_ac_opt_loop as ovn

    print(
        f"D dood dual_opp + tp={TP:.0%} no-trail/confirm "
        f"{START} .. {TODAY} seed={ovn.EQ0} sleeve={FRAC}",
        flush=True,
    )
    print("jobs=1 workers=1", flush=True)
    t0 = ovn._ms(START)
    t_end = ovn._ms(END)
    daily = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    trades = FLOW / f"F_trades_{TAG}_{LAB}.json"
    for p in (daily, trades):
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass

    print("init panel...", flush=True)
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    stamps = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end]
    ovn._WORKER["stamps_all"] = stamps
    print(f"stamps={len(stamps)}", flush=True)

    real_win = ovn._win

    def _win(lab: str):
        if lab == LAB:
            return lab, START, END
        return real_win(lab)

    ovn._win = _win  # type: ignore
    r = ovn._run_one((TAG, "A", LAB, _ov(), "1m"))
    if r.get("error"):
        raise RuntimeError(str(r.get("error")))
    if not daily.exists():
        raise RuntimeError(f"missing daily csv {daily}")

    days = [d for d in _summarize_daily(daily) if d["date"] and d["date"] <= TODAY]
    ref_dual = None
    ref_base = None
    if REF_DUAL.exists():
        try:
            ref_dual = json.loads(REF_DUAL.read_text(encoding="utf-8"))
        except Exception:
            ref_dual = None
    if REF_BASE.exists():
        try:
            ref_base = json.loads(REF_BASE.read_text(encoding="utf-8"))
        except Exception:
            ref_base = None

    eq_end = days[-1]["eq"] if days else None
    dual_eq = None
    if ref_dual:
        dual_eq = (ref_dual.get("dual") or {}).get("eq_end") or ref_dual.get("eq_end")
    base_eq = (ref_base or {}).get("eq_end")
    payload = {
        "note": (
            f"dood+dual_opp+固定止盈{TP:.0%}（触及即平，关trail/confirm）；"
            f"SL{SL:.0%}；日线 {START}→{TODAY}；未改台账/实盘。"
        ),
        "start": START,
        "end_inclusive": TODAY,
        "end_exclusive": END,
        "seed": ovn.EQ0,
        "sleeve_frac": FRAC,
        "tp": TP,
        "sl": SL,
        "entry_dual_opposite": True,
        "trail_off": True,
        "trail_confirm_off": True,
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_enter_dual_opp": r.get("n_enter_dual_opp"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "eq_end": eq_end,
        "dd_pct": days[-1]["dd_pct"] if days else None,
        "ref_dual_eq": dual_eq,
        "ref_base_eq": base_eq,
        "delta_vs_dual": (
            round(float(eq_end) - float(dual_eq), 2)
            if eq_end is not None and dual_eq is not None
            else None
        ),
        "delta_vs_base": (
            round(float(eq_end) - float(base_eq), 2)
            if eq_end is not None and base_eq is not None
            else None
        ),
        "days": days,
        "daily_csv": str(daily),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\nDUAL+TP10 {START} -> {TODAY}", flush=True)
    print(
        f"{'date':<12}{'eq':>10}{'dayPnL':>10}{'day%':>8}{'dd%':>8}",
        flush=True,
    )
    for d in days:
        pnl = "" if d["day_pnl"] is None else f"{d['day_pnl']:+.2f}"
        ret = "" if d["day_ret_pct"] is None else f"{d['day_ret_pct']:+.2f}"
        print(
            f"{d['date']:<12}{d['eq']:>10.2f}{pnl:>10}{ret:>8}{d['dd_pct']:>8.2f}",
            flush=True,
        )
    if days:
        print(
            f"end {days[-1]['eq']:.2f} dd {days[-1]['dd_pct']:.2f}% "
            f"enter={r.get('n_enter')} dual={r.get('n_enter_dual_opp')} "
            f"tp={r.get('n_tp')} sl={r.get('n_sl')} trail={r.get('n_trail')}",
            flush=True,
        )
    if payload["delta_vs_dual"] is not None:
        print(
            f"vs dual-noTP {dual_eq} delta={payload['delta_vs_dual']:+.2f}",
            flush=True,
        )
    if payload["delta_vs_base"] is not None:
        print(
            f"vs no-dual base {base_eq} delta={payload['delta_vs_base']:+.2f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
