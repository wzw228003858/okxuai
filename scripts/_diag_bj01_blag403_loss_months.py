# -*- coding: utf-8 -*-
"""Keep-trades for b4_03 vs base on Feb/May/Jul (relative loss months)."""
from __future__ import annotations

import csv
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
OUT = FLOW / "F_diag_bj01_blag403_loss_months.json"
MAX_WORKERS = 6
MONTHS = ["feb26", "may26", "jul26"]

KNIVES = [
    ("base", {}),
    ("b403", {"entry_btc_lag_skip": 0.003, "entry_btc_lag_min": 4}),
]


def _ov(extra: dict) -> dict:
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
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": True,
            "entry_btc_lag_skip": 0.0,
            "entry_btc_lag_min": 5,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    ov.update(extra)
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
            for k, v in sorted(by_r.items(), key=lambda kv: kv[1]["pnl"])
        },
        "by_side": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in by_side.items()
        },
    }


def _last_eq(tag: str, lab: str) -> float:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return round(float(last["已实现权益"]), 1)


def main() -> None:
    jobs = []
    for name, extra in KNIVES:
        for lab in MONTHS:
            tag = f"A_bj01_bld_{name}"
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("feb26")[1])
    last_ms = ovn._ms(ovn._win("jul26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            try:
                fut.result()
                print(f"  OK {tag}/{lab} eq={_last_eq(tag, lab)}", flush=True)
            except Exception as e:
                print(f"  FAIL {tag}/{lab}: {e}", flush=True)

    months_out = {}
    for lab in MONTHS:
        base_tr = json.loads(
            (FLOW / f"F_trades_A_bj01_bld_base_{lab}.json").read_text(encoding="utf-8")
        )
        b_tr = json.loads(
            (FLOW / f"F_trades_A_bj01_bld_b403_{lab}.json").read_text(encoding="utf-8")
        )
        base_eq = _last_eq("A_bj01_bld_base", lab)
        b_eq = _last_eq("A_bj01_bld_b403", lab)
        # set of (inst, entry_ts, side) for unique legs
        def key(t):
            return (t.get("inst"), t.get("entry_ts"), t.get("side"))

        base_keys = {key(t) for t in base_tr}
        b_keys = {key(t) for t in b_tr}
        only_base = [t for t in base_tr if key(t) not in b_keys]
        only_b = [t for t in b_tr if key(t) not in base_keys]
        months_out[lab] = {
            "base_eq": base_eq,
            "b403_eq": b_eq,
            "delta_eq": round(b_eq - base_eq, 1),
            "base": _bucket(base_tr),
            "b403": _bucket(b_tr),
            "only_base_skipped_by_blag": _bucket(only_base),
            "only_b403_new": _bucket(only_b),
            "worst_base_trades": sorted(
                [
                    {
                        "inst": t.get("inst"),
                        "day": t.get("day"),
                        "side": t.get("side"),
                        "reason": t.get("reason"),
                        "pnl": t.get("pnl"),
                        "hold_h": t.get("hold_h"),
                    }
                    for t in base_tr
                ],
                key=lambda x: float(x.get("pnl") or 0),
            )[:8],
            "worst_b403_trades": sorted(
                [
                    {
                        "inst": t.get("inst"),
                        "day": t.get("day"),
                        "side": t.get("side"),
                        "reason": t.get("reason"),
                        "pnl": t.get("pnl"),
                        "hold_h": t.get("hold_h"),
                    }
                    for t in b_tr
                ],
                key=lambda x: float(x.get("pnl") or 0),
            )[:8],
        }

    payload = {
        "note": (
            "b4_03 baseline vs no-blag base on relative-loss months Feb/May/Jul. "
            "only_base = legs base took that b403 did not (blag skip path)."
        ),
        "months": months_out,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # compact print
    for lab, m in months_out.items():
        print(
            f"{lab} base={m['base_eq']} b403={m['b403_eq']} d={m['delta_eq']} "
            f"skip_n={m['only_base_skipped_by_blag']['n']} "
            f"skip_pnl={m['only_base_skipped_by_blag']['pnl']} "
            f"new_n={m['only_b403_new']['n']} new_pnl={m['only_b403_new']['pnl']}",
            flush=True,
        )
        print(f"  base reasons {m['base']['by_reason']}", flush=True)
        print(f"  b403 reasons {m['b403']['by_reason']}", flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
