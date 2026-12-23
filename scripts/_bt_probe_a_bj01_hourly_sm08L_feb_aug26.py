# -*- coding: utf-8 -*-
"""A 现网：D 打板基线 + 每小时一波（bj01_entry_hours=0–23）。

对照 A 台账已有格（ugl_dom feb–aug26）。不改 sidecar / recommend。
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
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
OUT = FLOW / "F_probe_A_bj01_hourly_sm08L_feb_aug26.json"
TAG = "A_bj01_h24"
MONTHS = ["feb26", "mar26", "apr26", "may26", "jun26", "jul26", "aug26"]
# A 台账 ugl_dom 换锚格（2026-10-07）
BASE_A_LEDGER = {
    "feb26": 121.4,
    "mar26": 515.3,
    "apr26": 392.6,
    "may26": 272.0,
    "jun26": 314.2,
    "jul26": 255.4,
    "aug26": 255.0,
}
# D 台账同月（0/1 点）对照
BASE_D = {
    "feb26": 369.3,
    "mar26": 342.3,
    "apr26": 894.0,
    "may26": 1208.5,
    "jun26": 1516.6,
    "jul26": 633.8,
    "aug26": 452.2,
}


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(
        {
            "bj01_entry_hours": tuple(range(24)),
            "max_slots": 6,
            "min_abs_ret": 0.02,
            "major_up_policy": "",
            "major_up_thr_no_entry": False,
            "keep_trades": False,
            "stop_at_min_eq": False,
        }
    )
    return ov


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    n = os.cpu_count() or 8
    workers = max(1, min(6, n - 2, len(jobs), int(os.environ.get("BT_WORKERS") or 6)))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=A_bj01_h24 "
        f"hours=0-23 slots=6 wave_n=3",
        flush=True,
    )
    by = {}
    with ProcessPoolExecutor(
        max_workers=workers, initializer=ovn._init, initargs=(keep_ms, last_ms)
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(r["error"])
                eq = round(float(r.get("equity_end") or 0), 1)
                a0 = BASE_A_LEDGER[lab]
                d0 = BASE_D[lab]
                by[lab] = {
                    "eq": eq,
                    "base_a_ugl": a0,
                    "delta_vs_a": round(eq - a0, 1),
                    "base_d_01": d0,
                    "delta_vs_d": round(eq - d0, 1),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                    "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                }
                print(
                    f"  {lab} eq={eq} vsA={by[lab]['delta_vs_a']} "
                    f"vsD={by[lab]['delta_vs_d']} "
                    f"ent={by[lab]['n_enter']} sl={by[lab]['n_sl']} "
                    f"trail={by[lab]['n_trail']} sm={by[lab]['n_shallow_mae']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)
    payload = {
        "note": "A=D打板sm08L+每小时0–23；对照A台账ugl_dom与D台账0/1同月。未改台账。",
        "base_a_sum": round(sum(BASE_A_LEDGER.values()), 1),
        "base_d_sum": round(sum(BASE_D.values()), 1),
        "months": by,
    }
    if all(by.get(m, {}).get("eq") is not None for m in MONTHS):
        eqs = [by[m]["eq"] for m in MONTHS]
        payload["sum"] = round(sum(eqs), 1)
        payload["delta_vs_a"] = round(payload["sum"] - payload["base_a_sum"], 1)
        payload["delta_vs_d"] = round(payload["sum"] - payload["base_d_sum"], 1)
        ch = 500.0
        for e in eqs:
            ch *= float(e) / 500.0
        payload["chain"] = round(ch, 1)
        print(
            f"SUM {payload['sum']} vsA={payload['delta_vs_a']} "
            f"vsD={payload['delta_vs_d']} chain={payload['chain']}",
            flush=True,
        )
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
