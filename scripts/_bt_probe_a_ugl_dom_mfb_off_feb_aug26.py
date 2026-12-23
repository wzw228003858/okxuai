# -*- coding: utf-8 -*-
"""A ugl_dom+carry：关掉 major_flat 洗空（BTC 日开阈值抬到不可能触发）。

对照刚换锚的 feb–aug26。不改 sidecar / recommend。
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
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_A_ugl_dom_mfb_off_feb_aug26.json"
TAG = "A_mfb_off"
MONTHS = ["feb26", "mar26", "apr26", "may26", "jun26", "jul26", "aug26"]
BASE = {
    "feb26": 121.4,
    "mar26": 515.3,
    "apr26": 392.6,
    "may26": 272.0,
    "jun26": 314.2,
    "jul26": 255.4,
    "aug26": 255.0,
}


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
            "major_flat_min_btc": 9.0,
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


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    n = os.cpu_count() or 8
    workers = max(1, min(6, n - 2, len(jobs), int(os.environ.get("BT_WORKERS") or 6)))
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} knife=mfb_off", flush=True)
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
                base = BASE[lab]
                by[lab] = {
                    "eq": eq,
                    "base": base,
                    "delta": round(eq - base, 1),
                    "n_enter": int(r.get("n_enter") or 0),
                    "n_sl": int(r.get("n_sl") or 0),
                    "n_trail": int(r.get("n_trail") or 0),
                }
                print(
                    f"  {lab} eq={eq} base={base} d={by[lab]['delta']} "
                    f"sl={by[lab]['n_sl']} trail={by[lab]['n_trail']}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)
    payload = {
        "note": "A ugl_dom+carry 关 major_flat（min_btc=9 永不触发）。对照 2026-10-07 换锚。",
        "base_sum": round(sum(BASE.values()), 1),
        "months": by,
    }
    if all(by.get(m, {}).get("eq") is not None for m in MONTHS):
        payload["sum"] = round(sum(by[m]["eq"] for m in MONTHS), 1)
        payload["delta"] = round(payload["sum"] - payload["base_sum"], 1)
        print(f"SUM {payload['sum']} d={payload['delta']}", flush=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
