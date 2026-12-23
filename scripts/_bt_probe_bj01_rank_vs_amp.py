# -*- coding: utf-8 -*-
"""Probe: rank double-skip vs amp entry-filter. Does NOT touch recommend/ledger.

Knives (pool skip_board_head always for dominate; enter path varies):
  base   — sk=1 + enter_head_skip (正式双跳)
  sk0    — sk=0 + enter_head_skip (两边都不跳)
  sk2    — sk=2 + enter_head_skip (组池跳2+下单再跳2)
  p1only — sk=1 + 不下单跳名次
  a10    — sk=1 + 不下单跳名次 + 开仓 |rr|≥10% 丢掉
  a12    — sk=1 + 不下单跳名次 + |rr|≥12%
  a15    — sk=1 + 不下单跳名次 + |rr|≥15%

Months: jan/jun/sep/feb (杀手+赚月+新月) — 看名次还是振幅。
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
OUT = FLOW / "F_probe_bj01_rank_vs_amp_skip.json"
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
}

KNIVES: list[tuple[str, dict]] = [
    ("base", {"skip_board_head": 1, "bj01_enter_head_skip": True, "bj01_entry_skip_abs_ret": 0.0}),
    ("sk0", {"skip_board_head": 0, "bj01_enter_head_skip": True, "bj01_entry_skip_abs_ret": 0.0}),
    ("sk2", {"skip_board_head": 2, "bj01_enter_head_skip": True, "bj01_entry_skip_abs_ret": 0.0}),
    ("p1only", {"skip_board_head": 1, "bj01_enter_head_skip": False, "bj01_entry_skip_abs_ret": 0.0}),
    ("a10", {"skip_board_head": 1, "bj01_enter_head_skip": False, "bj01_entry_skip_abs_ret": 0.10}),
    ("a12", {"skip_board_head": 1, "bj01_enter_head_skip": False, "bj01_entry_skip_abs_ret": 0.12}),
    ("a15", {"skip_board_head": 1, "bj01_enter_head_skip": False, "bj01_entry_skip_abs_ret": 0.15}),
]


def _last_eq_dd(tag: str, lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty {tag}/{lab}")
    return float(last["已实现权益"]), float(last.get("累计最大回撤%") or 0), str(last.get("日期") or "")


def main() -> None:
    base = dict(ovn.BASE_A)
    jobs = []
    for name, kov in KNIVES:
        tag = f"A_bj01_rva_{name}"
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

    print(f"jobs={len(jobs)} workers={WORKERS} knives={[k[0] for k in KNIVES]} months={MONTHS}", flush=True)
    t0 = time.perf_counter()
    got: dict[str, dict[str, dict]] = {k[0]: {} for k in KNIVES}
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
            j = futs[fut]
            r = fut.result()
            tag, _book, lab = j[0], j[1], j[2]
            name = tag.replace("A_bj01_rva_", "")
            print("DONE", r.get("key"), "eq", r.get("equity_end"), "err", r.get("error"), flush=True)
            if r.get("error") or r.get("equity_end") is None:
                continue
            eq, dd, end = _last_eq_dd(tag, lab)
            ref = BASE_REF.get(lab)
            got[name][lab] = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "complete": end == MONTH_END[lab],
                "ref_base": ref,
                "delta_vs_base": None if ref is None else round(eq - ref, 1),
            }
            print(
                f"RESULT {name}/{lab} eq={eq:.1f} Δbase={got[name][lab]['delta_vs_base']}",
                flush=True,
            )

    print(f"wall={time.perf_counter()-t0:.0f}s", flush=True)
    # summary table
    print("\n=== eq by knife × month (Δ vs double-skip base ledger) ===", flush=True)
    hdr = "knife".ljust(8) + "".join(m.ljust(14) for m in MONTHS) + "sumΔ"
    print(hdr, flush=True)
    rows_out = {}
    for name, _ in KNIVES:
        cells = got.get(name) or {}
        parts = [name.ljust(8)]
        sum_d = 0.0
        n_d = 0
        row = {}
        for m in MONTHS:
            c = cells.get(m)
            if not c:
                parts.append("MISS".ljust(14))
                row[m] = None
                continue
            d = c.get("delta_vs_base")
            parts.append(f"{c['eq']:.0f}({d:+.0f})".ljust(14))
            if d is not None:
                sum_d += d
                n_d += 1
            row[m] = c
        parts.append(f"{sum_d:+.1f}" if n_d == len(MONTHS) else " partial")
        print("".join(parts), flush=True)
        rows_out[name] = {"months": row, "sum_delta": round(sum_d, 1) if n_d == len(MONTHS) else None}

    payload = {
        "note": "probe only; recommend/ledger untouched",
        "months": MONTHS,
        "base_ref": BASE_REF,
        "knives": {k: v for k, v in KNIVES},
        "results": rows_out,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
