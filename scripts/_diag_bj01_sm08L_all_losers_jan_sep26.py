# -*- coding: utf-8 -*-
"""全窗亏单分桶（不只亏月）：D 打板基线 sm08L jan–sep26。

keep_trades 九个月；对照赢单主路径（trail）。出刀前核对会不会砍 trail。
Recommend 未改。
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
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bj01_sm08L_all_losers_jan_sep26.json"
TAG = "A_bj01_sm_diag"
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
MAX_WORKERS = max(1, min(6, (os.cpu_count() or 4) - 2))


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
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


def _killers(trades: list[dict], n: int = 25) -> list[dict]:
    rows = sorted(trades, key=lambda t: float(t.get("pnl") or 0))
    out = []
    for t in rows[:n]:
        out.append(
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": round(float(t.get("pnl") or 0), 1),
                "day": t.get("day") or t.get("entry_day"),
                "rank_ret": t.get("rank_ret"),
                "hold_h": t.get("hold_h") or t.get("hold_min"),
                "peak_ret": t.get("peak_ret"),
                "mae_ret": t.get("mae_ret"),
            }
        )
    return out


def _month_loss_eq(lab: str) -> float | None:
    """Ledger cell if present."""
    p = FLOW / "F_D_STARS_LEDGER.json"
    if not p.exists():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    cell = ((raw.get("data") or {}).get("bj01_sm08L") or {}).get(lab)
    if not cell:
        return None
    try:
        return float(cell["eq"])
    except Exception:
        return None


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    workers = MAX_WORKERS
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
                tp = FLOW / f"F_trades_{TAG}_{lab}.json"
                trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
                losers = [t for t in trades if float(t.get("pnl") or 0) < 0]
                winners = [t for t in trades if float(t.get("pnl") or 0) > 0]
                month_rows[lab] = {
                    "eq": round(float(r.get("equity_end") or 0), 1),
                    "ledger_eq": _month_loss_eq(lab),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                    "all": _agg(trades),
                    "losers": _agg(losers),
                    "winners": _agg(winners),
                    "top_killers": _killers(losers, 15),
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
        if tp.exists():
            for t in json.loads(tp.read_text(encoding="utf-8")):
                t = dict(t)
                t["_lab"] = lab
                all_trades.append(t)

    losers = [t for t in all_trades if float(t.get("pnl") or 0) < 0]
    winners = [t for t in all_trades if float(t.get("pnl") or 0) > 0]

    # Hold buckets among SL losers (entry/exit path clue)
    sl_losers = [t for t in losers if str(t.get("reason") or "") == "sl"]
    hold_bins = {"<15m": 0, "15-60m": 0, "1-2h": 0, ">=2h": 0}
    for t in sl_losers:
        h = t.get("hold_h")
        if h is None and t.get("hold_min") is not None:
            try:
                h = float(t["hold_min"]) / 60.0
            except Exception:
                h = None
        try:
            hv = float(h) if h is not None else -1.0
        except Exception:
            hv = -1.0
        if hv < 0:
            continue
        if hv < 0.25:
            hold_bins["<15m"] += 1
        elif hv < 1.0:
            hold_bins["15-60m"] += 1
        elif hv < 2.0:
            hold_bins["1-2h"] += 1
        else:
            hold_bins[">=2h"] += 1

    # Loss months vs green months: where do lose pnl concentrate?
    lose_pnl_by_month = {
        lab: float((month_rows.get(lab) or {}).get("losers", {}).get("pnl") or 0)
        for lab in MONTHS
        if "error" not in (month_rows.get(lab) or {})
    }
    abs_loss_months = [
        lab
        for lab in MONTHS
        if float((month_rows.get(lab) or {}).get("eq") or 999) < 500
    ]

    payload = {
        "note": (
            "sm08L 全窗亏单（jan–sep26），不只亏月。"
            "赢钱主因应是 trail；刀不得主要切断 trail。"
        ),
        "ledger_living": "bj01_sm08L",
        "abs_loss_months_eq_lt_500": abs_loss_months,
        "lose_pnl_by_month": {k: round(v, 1) for k, v in lose_pnl_by_month.items()},
        "all_losers": _agg(losers),
        "all_winners": _agg(winners),
        "sl_loser_hold_bins": hold_bins,
        "top_killers_all": _killers(losers, 30),
        "months": month_rows,
        "knife_hints": [
            "优先对准全窗 losePnL 最大的 reason|side（常是 sl|long / sl|short / carry / div）。",
            "若 trail|long+trail|short 占赢盘，禁止拧 trail_arm/gap 当主循环。",
            "入场与出场都可出刀；禁 post_red / 大幅少开刷曲线。",
        ],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print(
        f"ALL losers n={payload['all_losers']['n']} pnl={payload['all_losers']['pnl']}",
        flush=True,
    )
    print("by_reason_side losers:", payload["all_losers"]["by_reason_side"], flush=True)
    print(
        f"ALL winners n={payload['all_winners']['n']} pnl={payload['all_winners']['pnl']}",
        flush=True,
    )
    print("by_reason_side winners:", payload["all_winners"]["by_reason_side"], flush=True)


if __name__ == "__main__":
    main()
