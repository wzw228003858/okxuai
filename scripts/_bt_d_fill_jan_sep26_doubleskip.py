# -*- coding: utf-8 -*-
"""D 打板基线 1–9月重测：双跳头 skip_board_head=1（组池+下单）。

2026-10-02：trail peak 前瞻虚成交修后强制全窗重填，换锚对照修前台账。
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
SEED = FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json"
OUT = FLOW / "F_probe_bj01_ps60_h1div_jan_sep26_doubleskip.json"
TAG = "A_bj01_ps60_h1div"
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
# 修前台账锚（含 trail hold_h=0 虚成交抬高；sep 已是双跳 882.9）
REF = {
    "jan26": 194.5,
    "feb26": 4073.5,
    "mar26": 1638.7,
    "apr26": 3036.6,
    "may26": 500.8,
    "jun26": 2717.4,
    "jul26": 756.1,
    "aug26": 1730.1,
    "sep26": 882.9,
}
WORKERS = max(1, min(9, int(os.environ.get("BT_WORKERS") or 8)))

OV = {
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
    "skip_board_head": 1,  # 双跳规定：组池+下单各跳1
    "bj01_skip_head_long_only": False,
    "skip_dd_6h": 0.0,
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
    "peak_stall_min": 60.0,
    "peak_stall_cap": 0.01,
    "bj01_skip_h1_after_h0_long_div": True,
}


def _last_eq_dd(lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        raise RuntimeError(f"empty {lab}")
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0.0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(OV)

    jobs = []
    for lab in MONTHS:
        p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
        jobs.append((TAG, "A", lab, ov, "1m"))

    print(
        f"jobs={len(jobs)} workers={WORKERS} tag={TAG} "
        f"skip_board_head=1 double_skip months={MONTHS}",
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
            if r.get("error"):
                continue
            if "/" not in key or r.get("equity_end") is None:
                continue
            _tag, lab = key.split("/", 1)
            eq, dd, end = _last_eq_dd(lab)
            ref = REF.get(lab)
            delta = (eq - ref) if ref is not None else None
            ok_end = end == MONTH_END[lab]
            got[lab] = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "complete": ok_end,
                "ref": ref,
                "delta": None if delta is None else round(delta, 1),
            }
            print(
                f"RESULT {lab} eq={eq:.1f} dd={dd:.1f} end={end} "
                f"ref={ref} Δ={got[lab]['delta']} complete={ok_end}",
                flush=True,
            )

    print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)
    missing = [m for m in MONTHS if m not in got]
    if missing:
        raise SystemExit(f"missing: {missing}")

    # compare table
    print("\n=== vs ledger REF ===", flush=True)
    for lab in MONTHS:
        g = got[lab]
        mark = "OK" if g.get("delta") == 0.0 else ("~" if abs(g.get("delta") or 99) < 1 else "DIFF")
        if not g["complete"]:
            mark = "INCOMPLETE"
        print(
            f"{lab}: new={g['eq']} ref={g['ref']} Δ={g['delta']} {mark}",
            flush=True,
        )

    payload = {
        "as_of": "2026-10-02",
        "rule": "skip_board_head=1 double (pool+try_enter)",
        "hold_gate": "1m",
        "fix": "next_hit_peak_box_no_persist",
        "note": "trail foresight peak fix; ref=pre-fix ledger",
        "months": got,
        "sum_new": round(sum(g["eq"] for g in got.values()), 1),
        "sum_ref": round(sum(REF[m] for m in MONTHS if m in REF), 1),
        "sum_delta": round(
            sum(g["eq"] for g in got.values()) - sum(REF[m] for m in MONTHS if m in REF),
            1,
        ),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    print(
        f"SUM new={payload['sum_new']} ref={payload['sum_ref']} "
        f"Δ={payload['sum_delta']}",
        flush=True,
    )

    # update seed (rebuild ledger separately after this script)
    raw: dict = {}
    if SEED.exists():
        raw = json.loads(SEED.read_text(encoding="utf-8"))
    cool = raw.setdefault("a5g05_cs2_mfb10", {}).setdefault("bj01_ps60_h1div", {})
    for lab, cell in got.items():
        cool[lab] = {
            "eq": cell["eq"],
            "dd": cell["dd"],
            "src": [f"runs/bt_flows/F_overnight_{TAG}_{lab}_daily.csv"],
            "note": "2026-10-02 trail peak虚成交修后双跳重测",
            "ref_pre_fix": cell["ref"],
            "delta_vs_pre_fix": cell["delta"],
            "complete": cell["complete"],
        }
    raw.setdefault("_settings", {}).update(
        {
            "as_of": "2026-10-02",
            "skip_board_head": 1,
            "skip_board_head_double": True,
            "trail_peak_fix": "next_hit_peak_box_no_persist",
            "filled_months": sorted(cool.keys()),
        }
    )
    SEED.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SEED updated", flush=True)


if __name__ == "__main__":
    main()
