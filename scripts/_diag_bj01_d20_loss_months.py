# -*- coding: utf-8 -*-
"""Keep-trades: d20 vs old blag403 (ratio1) on absolute-loss months Feb/Mar/Aug."""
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
OUT = FLOW / "F_diag_bj01_d20_loss_months.json"
MAX_WORKERS = 6
MONTHS = ["feb26", "mar26", "aug26"]

KNIVES = [
    ("r1", {"bj01_dom_amp_ratio": 1.0}),
    ("d20", {"bj01_dom_amp_ratio": 2.0}),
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
            "bj01_pad_other": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": True,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "bj01_dom_amp_ratio": 1.0,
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


def _worst(trades: list[dict], n: int = 8) -> list[dict]:
    return sorted(
        [
            {
                "inst": t.get("inst"),
                "day": t.get("day"),
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": t.get("pnl"),
                "hold_h": t.get("hold_h"),
            }
            for t in trades
        ],
        key=lambda x: float(x.get("pnl") or 0),
    )[:n]


def main() -> None:
    jobs = []
    for name, extra in KNIVES:
        for lab in MONTHS:
            tag = f"A_bj01_dld_{name}"
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("feb26")[1])
    last_ms = ovn._ms(ovn._win("aug26")[2]) - ovn.bt.HOUR_MS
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
        r1 = json.loads(
            (FLOW / f"F_trades_A_bj01_dld_r1_{lab}.json").read_text(encoding="utf-8")
        )
        d20 = json.loads(
            (FLOW / f"F_trades_A_bj01_dld_d20_{lab}.json").read_text(encoding="utf-8")
        )

        def key(t):
            return (t.get("inst"), t.get("entry_ts"), t.get("side"))

        r1_keys = {key(t) for t in r1}
        d20_keys = {key(t) for t in d20}
        only_r1 = [t for t in r1 if key(t) not in d20_keys]
        only_d20 = [t for t in d20 if key(t) not in r1_keys]
        r1_eq = _last_eq("A_bj01_dld_r1", lab)
        d20_eq = _last_eq("A_bj01_dld_d20", lab)
        months_out[lab] = {
            "r1_eq": r1_eq,
            "d20_eq": d20_eq,
            "delta_eq": round(d20_eq - r1_eq, 1),
            "r1": _bucket(r1),
            "d20": _bucket(d20),
            "only_r1_dropped_by_dom2": _bucket(only_r1),
            "only_d20_new": _bucket(only_d20),
            "worst_r1": _worst(r1),
            "worst_d20": _worst(d20),
        }

    payload = {
        "note": (
            "d20 (dom_amp_ratio=2) vs old blag403 ratio=1 on eq<500 months "
            "Feb/Mar/Aug. only_r1 = legs ratio1 took that d20 did not."
        ),
        "months": months_out,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for lab, m in months_out.items():
        print(
            f"{lab} r1={m['r1_eq']} d20={m['d20_eq']} d={m['delta_eq']} "
            f"drop_n={m['only_r1_dropped_by_dom2']['n']} "
            f"drop_pnl={m['only_r1_dropped_by_dom2']['pnl']} "
            f"new_n={m['only_d20_new']['n']} new_pnl={m['only_d20_new']['pnl']}",
            flush=True,
        )
        print(f"  r1 reasons {m['r1']['by_reason']}", flush=True)
        print(f"  d20 reasons {m['d20']['by_reason']}", flush=True)
        print(f"  d20 sides {m['d20']['by_side']}", flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
