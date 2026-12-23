# -*- coding: utf-8 -*-
"""全窗亏单分桶：A 基线 ugl_dom+carry，feb–aug26（台账已有格）。

keep_trades；对照赢单主路径。不改 sidecar / recommend。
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
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_A_ugl_dom_losers_feb_aug26.json"
TAG = "A_ugl_diag"
MONTHS = ["feb26", "mar26", "apr26", "may26", "jun26", "jul26", "aug26"]


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("ugl_dom"))
    ov.update(
        {
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.01,
            "dom_amp_ratio": 2.0,
            "dom_count_margin": 2,
            "skip_board_head": 1,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "major_flat_min_btc": 0.008,
            "div_exit_thr": 0.015,
            "div_entry_thr": 0.015,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 1800.0,
            "div_entry_max_lead": 0.05,
            "div_cool_h": 1.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
            "major_flat_short_cool_h": 2.0,
            "short_sl_board_cool_bj_day": True,
        }
    )
    return ov


def _agg(trades: list[dict]) -> dict:
    by_r: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_sr: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_side: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
        by_side[s]["n"] += 1
        by_side[s]["pnl"] += pnl
        key = f"{r}|{s}"
        by_sr[key]["n"] += 1
        by_sr[key]["pnl"] += pnl
    return {
        "n": len(trades),
        "pnl": round(sum(float(t.get("pnl") or 0) for t in trades), 1),
        "by_reason": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_r.items(), key=lambda x: x[1]["pnl"])
        },
        "by_side": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_side.items(), key=lambda x: x[1]["pnl"])
        },
        "by_reason_side": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_sr.items(), key=lambda x: x[1]["pnl"])
        },
    }


def _hold_bins(trades: list[dict]) -> dict:
    bins = {"<15m": [0, 0.0], "15-60m": [0, 0.0], "1-2h": [0, 0.0], ">=2h": [0, 0.0]}
    for t in trades:
        try:
            hv = float(t.get("hold_h"))
        except Exception:
            continue
        pnl = float(t.get("pnl") or 0)
        if hv < 0.25:
            k = "<15m"
        elif hv < 1.0:
            k = "15-60m"
        elif hv < 2.0:
            k = "1-2h"
        else:
            k = ">=2h"
        bins[k][0] += 1
        bins[k][1] += pnl
    return {k: {"n": v[0], "pnl": round(v[1], 1)} for k, v in bins.items()}


def _killers(trades: list[dict], n: int = 20) -> list[dict]:
    rows = sorted(trades, key=lambda t: float(t.get("pnl") or 0))
    out = []
    for t in rows[:n]:
        out.append(
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": round(float(t.get("pnl") or 0), 1),
                "day": t.get("day"),
                "entry_bj": t.get("entry_bj"),
                "hold_h": t.get("hold_h"),
                "rank_ret": t.get("rank_ret"),
                "px_ret": t.get("px_ret"),
                "hedge_side": t.get("hedge_side"),
            }
        )
    return out


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    n = os.cpu_count() or 8
    workers = max(1, min(6, n - 2, len(jobs), int(os.environ.get("BT_WORKERS") or 6)))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} keep_trades=1", flush=True)
    month_rows: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(r["error"])
                tp = FLOW / f"F_trades_{TAG}_{lab}.json"
                trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
                losers = [t for t in trades if float(t.get("pnl") or 0) < 0]
                winners = [t for t in trades if float(t.get("pnl") or 0) > 0]
                month_rows[lab] = {
                    "eq": round(float(r.get("equity_end") or 0), 1),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "losers": _agg(losers),
                    "winners": _agg(winners),
                    "sl_hold": _hold_bins(
                        [t for t in losers if str(t.get("reason") or "") == "sl"]
                    ),
                    "top_killers": _killers(losers, 8),
                }
                print(
                    f"  {lab} eq={month_rows[lab]['eq']} "
                    f"losePnL={month_rows[lab]['losers']['pnl']} "
                    f"winPnL={month_rows[lab]['winners']['pnl']} "
                    f"nL={month_rows[lab]['losers']['n']} nW={month_rows[lab]['winners']['n']}",
                    flush=True,
                )
            except Exception as e:
                month_rows[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    all_trades: list[dict] = []
    for lab in MONTHS:
        tp = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not tp.exists():
            continue
        for t in json.loads(tp.read_text(encoding="utf-8")):
            t = dict(t)
            t["_lab"] = lab
            all_trades.append(t)
    losers = [t for t in all_trades if float(t.get("pnl") or 0) < 0]
    winners = [t for t in all_trades if float(t.get("pnl") or 0) > 0]
    payload = {
        "note": "A ugl_dom+carry feb–aug26 全窗亏单。赢钱主因应是 trail；禁拧 trail 当主循环。",
        "months": month_rows,
        "all_losers": _agg(losers),
        "all_winners": _agg(winners),
        "sl_loser_hold": _hold_bins(
            [t for t in losers if str(t.get("reason") or "") == "sl"]
        ),
        "div_loser_hold": _hold_bins(
            [t for t in losers if "div" in str(t.get("reason") or "")]
        ),
        "carry_loser_hold": _hold_bins(
            [t for t in losers if "carry" in str(t.get("reason") or "") or "bj_open" in str(t.get("reason") or "")]
        ),
        "top_killers": _killers(losers, 25),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print("LOSERS", payload["all_losers"]["by_reason_side"], flush=True)
    print("WINNERS", payload["all_winners"]["by_reason_side"], flush=True)


if __name__ == "__main__":
    main()
