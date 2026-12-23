# -*- coding: utf-8 -*-
"""D 打板栈剥层消融（trail peak 修后干净引擎）。不改 recommend/台账。

顺序叠：
  bare   — bj01+1m，无 head / 无 ps60 / 无 h1div
  head1  — +双跳 head1
  ps60   — +peak_stall 60/1%
  full   — +h1div（=现网打板基线）

默认 1–9 月。jobs≈36 workers≈8。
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
OUT = FLOW / "F_probe_bj01_strip_ablation_jan_sep26.json"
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
MONTH_END = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "mar26": "2026-03-31",
    "apr26": "2026-04-30",
    "may26": "2026-05-31",
    "jun26": "2026-06-30",
    "jul26": "2026-07-31",
    "aug26": "2026-08-31",
    "sep26": "2026-09-30",
}
# 修后现网整栈锚（对照）
FULL_REF = {
    "jan26": 162.8,
    "feb26": 1342.5,
    "mar26": 731.5,
    "apr26": 981.6,
    "may26": 256.9,
    "jun26": 592.4,
    "jul26": 488.9,
    "aug26": 776.8,
    "sep26": 149.5,
}
WORKERS = max(1, min(9, int(os.environ.get("BT_WORKERS") or 8)))

CORE = {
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
    "skip_dd_6h": 0.10,
    "trail_arm": 0.03,
    "trail_gap": 0.005,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.01,
    "trail_split_2": False,
    "trail_confirm_sec": 0.0,
    "trail_confirm_1m": 0,
    "flat_bj_carry_1h": True,
    "flat_loss_bj_open": False,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "major_flat_min_btc": 0.008,
    "majors_maps_bar_ms": 60_000,
}

# name -> (tag, overlays). Sequential stack.
KNIVES: list[tuple[str, str, dict]] = [
    (
        "bare",
        "A_bj01_strip_bare",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": False,
        },
    ),
    (
        "head1",
        "A_bj01_strip_head1",
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": False,
        },
    ),
    (
        "ps60",
        "A_bj01_strip_ps60",
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 60.0,
            "peak_stall_cap": 0.01,
            "bj01_skip_h1_after_h0_long_div": False,
        },
    ),
    (
        "full",
        "A_bj01_ps60_h1div",  # reuse ledger tag / today's refill
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 60.0,
            "peak_stall_cap": 0.01,
            "bj01_skip_h1_after_h0_long_div": True,
        },
    ),
]


def _csv_ok(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    n = 0
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
            n += 1
    if not last:
        return False
    return str(last.get("日期") or "") == MONTH_END[lab] and n >= 27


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
        float(last.get("累计最大回撤%") or 0.0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    force = str(os.environ.get("BT_FORCE_REFILL") or "").strip() in ("1", "true", "yes")
    base = dict(ovn.BASE_A)
    jobs = []
    keep_tags: list[str] = []
    for name, tag, kov in KNIVES:
        ov = apply_spec_to_bt_kwargs(dict(base), get_spec("off"))
        ov.update(CORE)
        ov.update(kov)
        for lab in MONTHS:
            if (not force) and _csv_ok(tag, lab):
                keep_tags.append(f"{tag}/{lab}")
                continue
            p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            jobs.append((tag, "A", lab, ov, "1m"))

    print(
        f"jobs={len(jobs)} workers={WORKERS} keep={len(keep_tags)} "
        f"knives={[k[0] for k in KNIVES]} months={MONTHS} force={force}",
        flush=True,
    )
    t0 = time.perf_counter()
    if jobs:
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
                print(
                    "DONE",
                    r.get("key"),
                    "eq",
                    r.get("equity_end"),
                    "err",
                    r.get("error"),
                    flush=True,
                )
        print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)

    got: dict[str, dict[str, dict]] = {}
    print("\n=== strip ablation (post trail-peak fix) ===", flush=True)
    hdr = f"{'month':8}" + "".join(f"{n:>10}" for n, _, _ in KNIVES) + f"{'Δhead':>10}{'Δps60':>10}{'Δh1':>10}"
    print(hdr, flush=True)
    sums = {n: 0.0 for n, _, _ in KNIVES}
    for lab in MONTHS:
        row = {}
        eqs = {}
        for name, tag, _ in KNIVES:
            eq, dd, end = _last_eq_dd(tag, lab)
            ok = end == MONTH_END[lab]
            row[name] = {"eq": round(eq, 1), "dd": round(dd, 2), "end": end, "complete": ok, "tag": tag}
            eqs[name] = eq
            sums[name] += eq
        d_head = eqs["head1"] - eqs["bare"]
        d_ps = eqs["ps60"] - eqs["head1"]
        d_h1 = eqs["full"] - eqs["ps60"]
        got[lab] = {
            **row,
            "delta_head1": round(d_head, 1),
            "delta_ps60": round(d_ps, 1),
            "delta_h1div": round(d_h1, 1),
        }
        print(
            f"{lab:8}"
            + "".join(f"{eqs[n]:10.1f}" for n, _, _ in KNIVES)
            + f"{d_head:10.1f}{d_ps:10.1f}{d_h1:10.1f}",
            flush=True,
        )
    print(
        f"{'SUM':8}"
        + "".join(f"{sums[n]:10.1f}" for n, _, _ in KNIVES)
        + f"{sums['head1']-sums['bare']:10.1f}"
        f"{sums['ps60']-sums['head1']:10.1f}"
        f"{sums['full']-sums['ps60']:10.1f}",
        flush=True,
    )
    # full vs today's ledger refill
    print("\nfull vs ledger refill:", flush=True)
    for lab in MONTHS:
        eq = got[lab]["full"]["eq"]
        ref = FULL_REF[lab]
        print(f"  {lab} full={eq} ref={ref} Δ={eq-ref:+.1f}", flush=True)

    payload = {
        "as_of": "2026-10-02",
        "note": "clean-engine strip: bare→head1→ps60→h1div; trail peak fix on",
        "hold_gate": "1m",
        "knives": [k[0] for k in KNIVES],
        "tags": {k[0]: k[1] for k in KNIVES},
        "months": got,
        "sum": {n: round(sums[n], 1) for n, _, _ in KNIVES},
        "sum_delta": {
            "head1_vs_bare": round(sums["head1"] - sums["bare"], 1),
            "ps60_vs_head1": round(sums["ps60"] - sums["head1"], 1),
            "h1div_vs_ps60": round(sums["full"] - sums["ps60"], 1),
            "full_vs_bare": round(sums["full"] - sums["bare"], 1),
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
