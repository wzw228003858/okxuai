# -*- coding: utf-8 -*-
"""D 打板基线探针：多侧 BTC 滞后确认（C blag 思路）。不改 recommend/台账。

Knives:
  base   — 现网双跳基线
  blag4  — C 同款：双边 lag>0.5%/4m 顺延
  blag4L — 仅多侧 0.5%/4m
  blag5L — 仅多侧 0.5%/5m（C 曾用 blag5）

Months: jan/feb/jun/sep（杀手月+赚月+新月）
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_WORKERS"] = os.environ.get("BT_WORKERS") or "8"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_ps60_h1div_blag_long.json"
MONTHS = ["jan26", "feb26", "jun26", "sep26"]
MONTH_END = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "jun26": "2026-06-30",
    "sep26": "2026-09-30",
}
BASE_REF = {"jan26": 194.5, "feb26": 4073.5, "jun26": 2717.4, "sep26": 882.9}
WORKERS = max(1, min(8, int(os.environ.get("BT_WORKERS") or 8)))

BASE_OV = {
    "bj01_rev_entry": True,
    "bj01_entry_hours": (0, 1),
    "bj01_wave_n": 3,
    "bj01_wave_frac": 0.5,
    "bj01_min_abs_ret": 0.02,
    "bj01_turn_thr": 0.0,
    "bj01_dom_amp_ratio": 1.0,
    "bj01_scan_n": 80,
    "allow_mid_refill": False,
    "day_flow_mode": "off",
    "major_up_flip_long": False,
    "day_regime_tight_block_entry": False,
    "max_slots": 6,
    "skip_board_head": 1,
    "bj01_enter_head_skip": True,
    "bj01_skip_head_long_only": False,
    "skip_dd_6h": 0.0,
    "trail_arm": 0.03,
    "trail_gap": 0.005,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.01,
    "flat_bj_carry_1h": True,
    "flat_loss_bj_open": False,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "major_flat_min_btc": 0.008,
    "majors_maps_bar_ms": 60_000,
    "peak_stall_min": 60.0,
    "peak_stall_cap": 0.01,
    "bj01_skip_h1_after_h0_long_div": True,
    "day_pnl_regime": True,
    "hedge_flip_free_slots": 4,
}

KNIVES: list[tuple[str, dict]] = [
    ("base", {"entry_btc_lag_skip": 0.0, "entry_btc_lag_min": 4, "entry_btc_lag_long_only": False}),
    (
        "blag4",
        {
            "entry_btc_lag_skip": 0.005,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
        },
    ),
    (
        "blag4L",
        {
            "entry_btc_lag_skip": 0.005,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": True,
        },
    ),
    (
        "blag5L",
        {
            "entry_btc_lag_skip": 0.005,
            "entry_btc_lag_min": 5,
            "entry_btc_lag_long_only": True,
        },
    ),
]


def _last_eq_dd(tag: str, lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty {tag}/{lab}")
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    base = dict(ovn.BASE_A)
    jobs = []
    for name, kov in KNIVES:
        tag = f"A_bj01_blag_{name}"
        ov = apply_spec_to_bt_kwargs(dict(base), get_spec("off"))
        ov.update(BASE_OV)
        ov.update(kov)
        for lab in MONTHS:
            p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            jobs.append((tag, "A", lab, ov, "1m"))

    print(
        f"jobs={len(jobs)} workers={WORKERS} knives={[k[0] for k in KNIVES]} months={MONTHS}",
        flush=True,
    )
    t0 = time.perf_counter()
    got: dict[str, dict] = {}
    wins = [ovn._win(j[2]) for j in jobs]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=ovn._init,
        initargs=(keep, last),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            r = fut.result()
            key = str(r.get("key") or "")
            print(
                "DONE",
                key,
                "eq",
                r.get("equity_end"),
                "err",
                r.get("error"),
                flush=True,
            )
            if r.get("error") or "/" not in key or r.get("equity_end") is None:
                continue
            tag, lab = key.split("/", 1)
            eq, dd, end = _last_eq_dd(tag, lab)
            name = tag.replace("A_bj01_blag_", "")
            got.setdefault(name, {})[lab] = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "complete": end == MONTH_END[lab],
                "ref": BASE_REF[lab],
                "delta": round(eq - BASE_REF[lab], 1),
                "n_skip_btc_lag": r.get("n_skip_btc_lag"),
            }

    print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)
    print("\n=== RESULTS vs base ref ===", flush=True)
    for name, _ in KNIVES:
        row = got.get(name) or {}
        parts = []
        sum_eq = 0.0
        sum_d = 0.0
        n = 0
        for lab in MONTHS:
            g = row.get(lab)
            if not g:
                parts.append(f"{lab}=--")
                continue
            parts.append(f"{lab}={g['eq']:.1f}(Δ{g['delta']:+.1f})")
            sum_eq += g["eq"]
            sum_d += g["delta"]
            n += 1
        print(
            f"{name:8} {' | '.join(parts)} | sum={sum_eq:.1f} sumΔ={sum_d:+.1f} n={n}",
            flush=True,
        )

    payload = {
        "as_of": time.strftime("%Y-%m-%d"),
        "note": "D bj01+ps60+h1div + blag probe; recommend/ledger untouched",
        "ref": BASE_REF,
        "knives": {k: v for k, v in KNIVES},
        "results": got,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
