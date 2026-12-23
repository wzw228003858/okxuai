# -*- coding: utf-8 -*-
"""sm08L 基线剥层消融（leave-one-out + bare）。不改 recommend/台账。

相对现网全栈（mild_thin + carry + h1div + blag0.3%/4m + dom2 + dd6 空10%/多8%
+ hold15 + sm08L），每次只关掉一层；另加 bare（全层关）作地板。

窗：oct25–sep26。jobs≈10×12；workers≈min(8, cpu-2)。
"""
from __future__ import annotations

import csv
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
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_sm08L_ablation_oct25_sep26.json"
MAX_WORKERS = max(1, min(8, (os.cpu_count() or 4) - 2))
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

# 台账 sm08L 锚（对照；本探针仍重跑 full 校验同引擎）
SM08L_REF = {
    "oct25": 2759.5,
    "nov25": 441.8,
    "dec25": 775.9,
    "jan26": 1344.5,
    "feb26": 598.0,
    "mar26": 419.5,
    "apr26": 2469.2,
    "may26": 1608.7,
    "jun26": 2200.8,
    "jul26": 840.7,
    "aug26": 601.4,
    "sep26": 671.1,
}

# Full-stack defaults for sm08L baseline
FULL = {
    "skip_board_head": 0,
    "bj01_enter_head_skip": False,
    "peak_stall_min": 0.0,
    "peak_stall_cap": 0.0,
    "bj01_thin_mode": "skip_mild_thin",
    "bj01_thin_vol_pct": 0.5,
    "bj01_mild_ar": 0.10,
    "bj01_pad_other": True,
    "bj01_dom_amp_ratio": 2.0,
    "bj01_min_abs_ret": 0.02,
    "bj01_skip_h1_after_h0_long_div": True,
    "flat_bj_carry_1h": True,
    "flat_loss_bj_open": False,
    "entry_btc_lag_skip": 0.003,
    "entry_btc_lag_min": 4,
    "entry_btc_lag_long_only": False,
    "entry_skip_prior1h_ext": 0.0,
    "sl_sibling_flat": False,
    "skip_dd_6h": 0.10,
    "skip_dd_6h_long": 0.08,
    "bj01_pool_skip_blocked": True,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "div_entry_max_lead": 0.05,
    "div_exit_min_btc": 0.008,
    "div_exit_min_hold_sec": 900.0,
    "div_exit_keep_profit": True,
    "div_lookback_h": 2.0,
    "trail_arm": 0.03,
    "trail_gap": 0.005,
    "keep_trades": False,
    "stop_at_min_eq": False,
    "bj01_long_max_abs_ret": 0.0,
    "bj01_mix_policy": "",
    "shallow_mae_thr": 0.08,
    "shallow_mae_peak_cap": 0.01,
    "shallow_mae_long_only": True,
    # 2026-10-23 h60 omit: peak≥0.2% + hold≥40 (was loose thr only)
    "ct_shape_min": 30,
    "ct_shape_peak_cap": 0.01,
    "ct_shape_stuck_rc": 0.01,
    "ct_shape_close_rc": 0.03,
    "ct_shape_min_mae": 0.03,
    "ct_shape_win_down": 15,
    "ct_shape_win_net": 0.01,
    "ct_shape_long_only": True,
    "ct_shape_net_last": 0.02,
    "ct_shape_no_touch": True,
    "ct_shape_max_bounce": 0.0,
    "ct_shape_max_hold_min": 60,
    "ct_shape_min_hold_min": 40,
    "ct_shape_min_peak": 0.002,
    "aixbt_exit": True,
    "dead_leg_min": 0.0,
    "mae_dom_ratio": 0.0,
    # 2026-10-11: cancel t_hit+30s post-exit entry gate (bj01 0/1 only; poll grid stays).
    "entry_refill_wait_sec": 0.0,
}

# leave-one-out overlays (applied on top of FULL)
KNIVES: list[tuple[str, dict]] = [
    ("full", {}),
    (
        "nosm",
        {
            "shallow_mae_thr": 0.0,
            "shallow_mae_long_only": False,
        },
    ),
    (
        "nodd6L",
        {
            # both sides 10% (drop long-only 8%)
            "skip_dd_6h_long": 0.10,
        },
    ),
    (
        "nohold15",
        {
            # overnight default was 30m
            "div_exit_min_hold_sec": 1800.0,
        },
    ),
    (
        "nodom",
        {
            "bj01_dom_amp_ratio": 1.0,
        },
    ),
    (
        "noblag",
        {
            "entry_btc_lag_skip": 0.0,
        },
    ),
    (
        "noh1div",
        {
            "bj01_skip_h1_after_h0_long_div": False,
        },
    ),
    (
        "nocarry",
        {
            "flat_bj_carry_1h": False,
        },
    ),
    (
        "nothin",
        {
            "bj01_thin_mode": "",
        },
    ),
    (
        "bare",
        {
            "bj01_thin_mode": "",
            "flat_bj_carry_1h": False,
            "bj01_skip_h1_after_h0_long_div": False,
            "entry_btc_lag_skip": 0.0,
            "bj01_dom_amp_ratio": 1.0,
            "skip_dd_6h": 0.0,
            "skip_dd_6h_long": 0.0,
            "div_exit_min_hold_sec": 1800.0,
            "shallow_mae_thr": 0.0,
            "shallow_mae_long_only": False,
        },
    ),
]


def _tag(name: str) -> str:
    return f"A_bj01_abl_{name}"


def _name_from_tag(tag: str) -> str:
    return tag.replace("A_bj01_abl_", "")


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(extra)
    return ov


MONTH_END = {
    "oct25": "2025-10-31",
    "nov25": "2025-11-30",
    "dec25": "2025-12-31",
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


def _csv_complete(tag: str, lab: str) -> bool:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    if not p.exists():
        return False
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return bool(last) and str(last.get("日期") or "") == MONTH_END[lab]


def _last_eq(tag: str, lab: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, f"{tag}/{lab}"
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
    }


def _chain(eqs: list[float]) -> float:
    x = 500.0
    for e in eqs:
        x *= float(e) / 500.0
    return round(x, 1)


def main() -> None:
    jobs = []
    by_knife: dict[str, dict] = {n: {} for n, _ in KNIVES}
    for name, extra in KNIVES:
        for lab in MONTHS:
            tag = _tag(name)
            if _csv_complete(tag, lab):
                by_knife[name][lab] = {
                    **_last_eq(tag, lab),
                    "n_enter": 0,
                    "n_sl": 0,
                    "n_trail": 0,
                    "resumed": True,
                }
                print(
                    f"  skip done {name}/{lab} eq={by_knife[name][lab]['eq']}",
                    flush=True,
                )
                continue
            jobs.append((tag, "A", lab, _ov(extra), "1m"))
            for p in (
                FLOW / f"F_overnight_{tag}_{lab}_daily.csv",
                FLOW / f"F_trades_{tag}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
    workers = max(1, min(MAX_WORKERS, len(jobs) or 1))
    keep_ms = ovn._ms(ovn._win("oct25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knives={len(KNIVES)} months={len(MONTHS)}",
        flush=True,
    )
    if jobs:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                tag, _b, lab, _ovk, _p = futs[fut]
                name = _name_from_tag(tag)
                try:
                    r = fut.result()
                    eqd = _last_eq(tag, lab)
                    row = {
                        **eqd,
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
                    }
                    by_knife[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                        f"sm={row['n_shallow_mae']}",
                        flush=True,
                    )
                except Exception as e:
                    by_knife[name][lab] = {"error": str(e)}
                    print(f"  FAIL {name}/{lab}: {e}", flush=True)

    ref = [SM08L_REF[lab] for lab in MONTHS]
    summary = {}
    for name, months in by_knife.items():
        eqs = [
            float((months.get(lab) or {}).get("eq", float("nan"))) for lab in MONTHS
        ]
        ok = [e for e in eqs if e == e]
        s: dict = {
            "months": {lab: months.get(lab) for lab in MONTHS},
            "eqs": [None if e != e else round(e, 1) for e in eqs],
            "sum": round(sum(ok), 1) if len(ok) == len(MONTHS) else None,
            "n_ok": len(ok),
        }
        if s["sum"] is not None:
            s["chain"] = _chain(ok)
            s["ref_sum"] = round(sum(ref), 1)
            s["ref_chain"] = _chain(ref)
            s["delta_sum"] = round(float(s["sum"]) - sum(ref), 1)
            s["delta_chain"] = round(s["chain"] - s["ref_chain"], 1)
            s["deltas"] = [
                None if a is None else round(float(a) - float(b), 1)
                for a, b in zip(s["eqs"], ref)
            ]
            negs = [d for d in s["deltas"] if d is not None and d < 0]
            s["worst_delta"] = min(negs) if negs else 0.0
            s["n_neg_months"] = len(negs)
            # vs full run (if present)
            full_eqs = [
                float((by_knife.get("full") or {}).get(lab, {}).get("eq", float("nan")))
                for lab in MONTHS
            ]
            if all(e == e for e in full_eqs) and name != "full":
                s["vs_full_sum"] = round(float(s["sum"]) - sum(full_eqs), 1)
                s["vs_full_chain"] = round(s["chain"] - _chain(full_eqs), 1)
                s["vs_full_deltas"] = [
                    round(float(a) - float(b), 1) for a, b in zip(ok, full_eqs)
                ]
                vf_negs = [d for d in s["vs_full_deltas"] if d < 0]
                s["vs_full_worst"] = min(vf_negs) if vf_negs else 0.0
        summary[name] = s

    # marginal: removing layer X → Δ vs full (negative = layer was helping)
    marginal = {}
    full_s = summary.get("full") or {}
    for name, s in summary.items():
        if name == "full" or s.get("vs_full_sum") is None:
            continue
        marginal[name] = {
            "layer_removed": name[2:] if name.startswith("no") else name,
            "delta_sum_vs_full": s["vs_full_sum"],
            "delta_chain_vs_full": s["vs_full_chain"],
            "worst_month_vs_full": s.get("vs_full_worst"),
            # positive contribution of the layer ≈ -vs_full when removed
            "layer_sum_contrib": round(-float(s["vs_full_sum"]), 1),
            "layer_chain_contrib": round(-float(s["vs_full_chain"]), 1),
        }

    payload = {
        "note": (
            "sm08L baseline leave-one-out ablation + bare. "
            "oct25–sep26 compound. Recommend untouched."
        ),
        "sm08L_ref": SM08L_REF,
        "months": MONTHS,
        "knives": summary,
        "marginal_vs_full": marginal,
        "order_by_sum_contrib": sorted(
            marginal.items(),
            key=lambda kv: float(kv[1]["layer_sum_contrib"]),
            reverse=True,
        ),
    }
    # JSON-serialize order list
    payload["order_by_sum_contrib"] = [
        {"knife": k, **v} for k, v in payload["order_by_sum_contrib"]
    ]
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print("\n=== leave-one-out (Δsum vs full; +contrib = layer helped) ===", flush=True)
    for name, s in summary.items():
        print(
            f"{name:8s} sum={s.get('sum')} Δref={s.get('delta_sum')} "
            f"vs_full={s.get('vs_full_sum')} chain={s.get('chain')}",
            flush=True,
        )
    if marginal:
        print("\nlayer contrib (sum):", flush=True)
        for row in payload["order_by_sum_contrib"]:
            print(
                f"  {row['knife']:8s} contrib={row['layer_sum_contrib']:+.1f} "
                f"(remove → {row['delta_sum_vs_full']:+.1f})",
                flush=True,
            )


if __name__ == "__main__":
    main()
