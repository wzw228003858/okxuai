# -*- coding: utf-8 -*-
"""keep_trades: D baseline dd6L08 loss months Nov25/Mar26 + win Apr for trail check.

Recommend untouched.
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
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

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bj01_dd6L08_loss_months.json"
TAG = "A_bj01_d08d"
MONTHS = ["nov25", "mar26", "apr26"]
MAX_WORKERS = 3


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
            "bj01_pad_other": True,
            "bj01_dom_amp_ratio": 2.0,
            "bj01_min_abs_ret": 0.02,
            "bj01_skip_h1_after_h0_long_div": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
            "entry_skip_prior1h_ext": 0.0,
            "sl_sibling_flat": False,
            "skip_dd_6h": 0.10,
            "skip_dd_6h_long": 0.08,
            "bj01_pool_skip_blocked": True,
            "div_exit_thr": 0.015,
            "div_entry_thr": 0.015,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 900.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _fmt(d: dict) -> dict:
    return {
        k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
        for k, v in sorted(d.items(), key=lambda kv: kv[1]["pnl"])
    }


def _row(t: dict) -> dict:
    h = str(t.get("entry_bj") or "")
    return {
        "inst": str(t.get("inst") or "").split("-")[0],
        "side": t.get("side"),
        "reason": t.get("reason"),
        "pnl": round(float(t.get("pnl") or 0), 1),
        "day": t.get("day"),
        "h": h[11:13] if len(h) >= 13 else "",
        "rr": round(float(t.get("rank_ret") or 0), 4),
        "hold_h": t.get("hold_h"),
    }


def _bucket(trades: list) -> dict:
    by_r: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_s: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_rs: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_h: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    sl_h: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_d: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        h = str(t.get("entry_bj") or "")[11:13]
        d = str(t.get("day") or "?")
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
        by_s[s]["n"] += 1
        by_s[s]["pnl"] += pnl
        by_rs[f"{r}|{s}"]["n"] += 1
        by_rs[f"{r}|{s}"]["pnl"] += pnl
        by_h[f"{h}|{s}"]["n"] += 1
        by_h[f"{h}|{s}"]["pnl"] += pnl
        by_d[d]["n"] += 1
        by_d[d]["pnl"] += pnl
        if r == "sl":
            sl_h[f"{h}|{s}"]["n"] += 1
            sl_h[f"{h}|{s}"]["pnl"] += pnl
    return {
        "n": len(trades),
        "pnl": round(sum(float(t.get("pnl") or 0) for t in trades), 1),
        "by_reason": _fmt(by_r),
        "by_side": _fmt(by_s),
        "by_rs": _fmt(by_rs),
        "by_hour_side": _fmt(by_h),
        "sl_hour_side": _fmt(sl_h),
        "worst_days": list(_fmt(by_d).items())[:8],
    }


def main() -> None:
    jobs = []
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            p.unlink(missing_ok=True)
        jobs.append((TAG, "A", lab, _ov(), "1m"))
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("nov25")[1])
    last_ms = ovn._ms(ovn._win("apr26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    run = {}
    with ProcessPoolExecutor(
        max_workers=workers, initializer=ovn._init, initargs=(keep_ms, last_ms)
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                run[lab] = r
                print(
                    f"  {lab} eq={r.get('equity_end') or r.get('eq')} "
                    f"ent={r.get('n_enter')} sl={r.get('n_sl')} trail={r.get('n_trail')}",
                    flush=True,
                )
            except Exception as e:
                run[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    out = {}
    for lab in MONTHS:
        tp = FLOW / f"F_trades_{TAG}_{lab}.json"
        trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
        if isinstance(trades, dict):
            trades = trades.get("trades") or []
        r = run.get(lab) or {}
        out[lab] = {
            "eq": r.get("equity_end") or r.get("eq"),
            "n_enter": r.get("n_enter"),
            "n_sl": r.get("n_sl"),
            "n_trail": r.get("n_trail"),
            "error": r.get("error"),
            "bucket": _bucket(list(trades)),
            "killers": [_row(t) for t in sorted(trades, key=lambda x: float(x.get("pnl") or 0))[:12]],
            "winners": [
                _row(t) for t in sorted(trades, key=lambda x: -float(x.get("pnl") or 0))[:8]
            ],
        }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
