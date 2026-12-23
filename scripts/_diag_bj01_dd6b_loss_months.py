# -*- coding: utf-8 -*-
"""Keep-trades buckets for dd6b abs-loss months Feb/Mar/Aug. Recommend untouched."""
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
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bj01_dd6b_loss_months.json"
MAX_WORKERS = 3
MONTHS = ["feb26", "mar26", "aug26"]
TAG = "A_bj01_dd6b_diag"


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
            "bj01_skip_h1_after_h0_long_div": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
            "entry_skip_prior1h_ext": 0.0,
            "sl_sibling_flat": False,
            "skip_dd_6h": 0.10,
            "bj01_pool_skip_blocked": True,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _bucket(trades: list[dict]) -> dict:
    by_r: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_side: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
        by_side[s]["n"] += 1
        by_side[s]["pnl"] += pnl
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
                "entry_bj": t.get("entry_bj") or t.get("entry_day"),
                "rank_ret": t.get("rank_ret"),
            }
        )
    return out


def main() -> None:
    jobs = []
    for lab in MONTHS:
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        jobs.append((TAG, "A", lab, _ov(), "1m"))
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("feb26")[1])
    last_ms = ovn._ms(ovn._win("aug26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    by_lab: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                tp = FLOW / f"F_trades_{tag}_{lab}.json"
                trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
                if isinstance(trades, dict):
                    trades = trades.get("trades") or []
                eq = float(r.get("equity_end_realized") or r.get("eq") or 0)
                row = {
                    "eq": round(eq, 1),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "bucket": _bucket(list(trades)),
                    "killers": _killers(list(trades)),
                }
                by_lab[lab] = row
                print(
                    f"  {lab} eq={row['eq']} ent={row['n_enter']} "
                    f"sl={row['n_sl']} trail={row['n_trail']} "
                    f"side={row['bucket']['by_side']}",
                    flush=True,
                )
            except Exception as e:
                by_lab[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    payload = {
        "note": "dd6b keep_trades on abs-loss months Feb/Mar/Aug for next knife.",
        "tag": TAG,
        "months": by_lab,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
