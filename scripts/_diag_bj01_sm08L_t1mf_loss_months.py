# -*- coding: utf-8 -*-
"""D 打板基线 t1mf：全月脊亏单分桶 + 绝对亏月杀手单。出刀前对照赢单 trail。"""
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
OUT = FLOW / "F_diag_bj01_sm08L_t1mf_loss_months.json"
TAG = "A_bj01_sm_t1mf_diag"
MONTHS = [
    "oct25",
    "nov25",
    "dec25",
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
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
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
        "by_reason_side": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_sr.items(), key=lambda x: x[1]["pnl"])
        },
    }


def _killers(trades: list[dict], n: int = 12) -> list[dict]:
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
                "entry_bj": t.get("entry_bj"),
                "rank_ret": t.get("rank_ret"),
                "hold_h": t.get("hold_h"),
            }
        )
    return out


def _ledger_eq(lab: str) -> float | None:
    p = FLOW / "F_D_STARS_LEDGER.json"
    if not p.exists():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    cell = ((raw.get("data") or {}).get("bj01_sm08L") or {}).get(lab)
    try:
        return float(cell["eq"]) if cell else None
    except Exception:
        return None


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    workers = MAX_WORKERS
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)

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
                leq = _ledger_eq(lab)
                month_rows[lab] = {
                    "eq": round(float(r.get("equity_end") or 0), 1),
                    "ledger_eq": leq,
                    "abs_loss": (leq is not None and leq < 500)
                    or float(r.get("equity_end") or 0) < 500,
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "losers": _agg(losers),
                    "winners": _agg(winners),
                    "top_killers": _killers(losers, 12),
                }
                print(
                    f"  {lab} eq={month_rows[lab]['eq']} "
                    f"lose={month_rows[lab]['losers']['pnl']} "
                    f"win={month_rows[lab]['winners']['pnl']} "
                    f"abs_loss={month_rows[lab]['abs_loss']}",
                    flush=True,
                )
            except Exception as e:
                month_rows[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    # cross-month: abs-loss vs green lose buckets
    abs_labs = [m for m in MONTHS if (month_rows.get(m) or {}).get("abs_loss")]
    green_labs = [m for m in MONTHS if m not in abs_labs and "error" not in (month_rows.get(m) or {})]
    def _merge(labs: list[str], key: str) -> dict:
        buckets: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
        for lab in labs:
            for k, v in ((month_rows.get(lab) or {}).get(key) or {}).get("by_reason_side") or {}.items():
                buckets[k]["n"] += int(v["n"])
                buckets[k]["pnl"] += float(v["pnl"])
        return {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(buckets.items(), key=lambda x: x[1]["pnl"])
        }

    payload = {
        "note": "t1mf sm08L oct25–sep26 lose/win buckets; abs_loss=eq<500",
        "tag": TAG,
        "months": MONTHS,
        "abs_loss_months": abs_labs,
        "by_month": month_rows,
        "abs_loss_lose_buckets": _merge(abs_labs, "losers"),
        "green_lose_buckets": _merge(green_labs, "losers"),
        "green_win_buckets": _merge(green_labs, "winners"),
        "abs_loss_win_buckets": _merge(abs_labs, "winners"),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print("ABS loss months:", abs_labs, flush=True)
    print("ABS lose buckets:", payload["abs_loss_lose_buckets"], flush=True)
    print("GREEN lose buckets:", payload["green_lose_buckets"], flush=True)
    print("GREEN win buckets (top):", list(payload["green_win_buckets"].items())[-5:], flush=True)


if __name__ == "__main__":
    main()
