# -*- coding: utf-8 -*-
"""keep_trades Nov25 hold15 — ledger loss month (~250). Recommend untouched."""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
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
OUT = FLOW / "F_diag_bj01_hold15_nov25.json"
TAG = "A_bj01_h15_nov25d"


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
            "sl_sibling_flat": False,
            "skip_dd_6h": 0.10,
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


def _bucket(trades: list) -> dict:
    by_r: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_s: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_d: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        d = str(t.get("day") or "?")
        pnl = float(t.get("pnl") or 0)
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
        by_s[s]["n"] += 1
        by_s[s]["pnl"] += pnl
        by_d[d]["n"] += 1
        by_d[d]["pnl"] += pnl
    fmt = lambda x: {
        k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
        for k, v in sorted(x.items(), key=lambda kv: kv[1]["pnl"])
    }
    return {
        "n": len(trades),
        "pnl": round(sum(float(t.get("pnl") or 0) for t in trades), 1),
        "by_reason": fmt(by_r),
        "by_side": fmt(by_s),
        "worst_days": list(fmt(by_d).items())[:8],
    }


def main() -> None:
    lab = "nov25"
    for p in (
        FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
        FLOW / f"F_trades_{TAG}_{lab}.json",
    ):
        p.unlink(missing_ok=True)
    job = (TAG, "A", lab, _ov(), "1m")
    keep_ms = ovn._ms(ovn._win(lab)[1])
    last_ms = ovn._ms(ovn._win(lab)[2]) - ovn.bt.HOUR_MS
    print("jobs=1 workers=1", flush=True)
    with ProcessPoolExecutor(
        max_workers=1, initializer=ovn._init, initargs=(keep_ms, last_ms)
    ) as ex:
        r = ex.submit(ovn._run_one, job).result()
    tp = FLOW / f"F_trades_{TAG}_{lab}.json"
    trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
    if isinstance(trades, dict):
        trades = trades.get("trades") or []
    killers = sorted(trades, key=lambda t: float(t.get("pnl") or 0))[:12]
    krows = [
        {
            "inst": str(t.get("inst") or "").split("-")[0],
            "side": t.get("side"),
            "reason": t.get("reason"),
            "pnl": round(float(t.get("pnl") or 0), 1),
            "day": t.get("day"),
            "h": str(t.get("entry_bj") or "")[11:13],
            "rr": round(float(t.get("rank_ret") or 0), 4),
            "hold_h": t.get("hold_h"),
        }
        for t in killers
    ]
    d4 = [t for t in trades if t.get("day") == "2025-11-04"]
    payload = {
        "eq": r.get("equity_end") or r.get("eq"),
        "n_enter": r.get("n_enter"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "bucket": _bucket(list(trades)),
        "killers": krows,
        "nov4": [
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": round(float(t.get("pnl") or 0), 1),
                "h": str(t.get("entry_bj") or "")[11:13],
                "rr": round(float(t.get("rank_ret") or 0), 4),
            }
            for t in d4
        ],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
