# -*- coding: utf-8 -*-
"""D 打板基线 sm08L × 冻榜 ticker~24H |涨跌幅|≥10% 变体。

参数：bj01_ticker_24h_min_abs=0.10
  = 组池时还要求 |open(H)/open(H-24h)-1| ≥ 10%（对标 live ticker last/open24h）
  与 bj01_min_abs_ret=0.02（open-Nh）独立。

对照：full（关）vs t24_10。窗 may25–sep26（与现触发价+1s 台账窗对齐）。
不改 recommend / 台账。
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
OUT = FLOW / "F_probe_bj01_sm08L_t24_10_may25_sep26.json"
MAX_WORKERS = max(1, min(8, (os.cpu_count() or 4) - 2))
MONTHS = [
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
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
MONTH_END = {
    "may25": "2025-05-31",
    "jun25": "2025-06-30",
    "jul25": "2025-07-31",
    "aug25": "2025-08-31",
    "sep25": "2025-09-30",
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
# 触发价+1s 台账锚（对照；本探针仍重跑 full）
SM08L_REF = {
    "may25": 343.8,
    "jun25": 468.0,
    "jul25": 1412.0,
    "aug25": 198.7,
    "sep25": 269.9,
    "oct25": 561.6,
    "nov25": 265.2,
    "dec25": 424.2,
    "jan26": 940.7,
    "feb26": 262.5,
    "mar26": 348.8,
    "apr26": 876.4,
    "may26": 916.4,
    "jun26": 1160.5,
    "jul26": 466.7,
    "aug26": 378.6,
    "sep26": 481.4,
}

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
    "bj01_ticker_24h_min_abs": 0.0,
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
    "dead_leg_min": 0.0,
    "mae_dom_ratio": 0.0,
}

KNIVES: list[tuple[str, dict]] = [
    ("full", {}),
    ("t24_10", {"bj01_ticker_24h_min_abs": 0.10}),
]


def _tag(name: str) -> str:
    return f"A_bj01_t24_{name}"


def _name_from_tag(tag: str) -> str:
    return tag.replace("A_bj01_t24_", "")


def _ov(extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(extra)
    return ov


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
    keep_ms = ovn._ms(ovn._win("may25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knives={len(KNIVES)} months={len(MONTHS)}",
        flush=True,
    )
    print(
        "knife=t24_10: bj01_ticker_24h_min_abs=0.10 "
        "(|open24|≥10% on freeze pool; Nh min_abs still 2%)",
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
                        "n_skip_bj01_t24": int(r.get("n_skip_bj01_t24") or 0),
                    }
                    by_knife[name][lab] = row
                    print(
                        f"  {name}/{lab} eq={row['eq']} "
                        f"ent={row['n_enter']} sl={row['n_sl']} trail={row['n_trail']} "
                        f"skip_t24={row['n_skip_bj01_t24']}",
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
            "eqs": {lab: (months.get(lab) or {}).get("eq") for lab in MONTHS},
            "sum": round(sum(ok), 1) if len(ok) == len(MONTHS) else None,
            "chain": _chain(ok) if len(ok) == len(MONTHS) else None,
            "months": months,
        }
        if len(ok) == len(MONTHS) and name != "full":
            d = [a - b for a, b in zip(eqs, ref)]
            s["delta_vs_ref"] = {
                "sum": round(sum(d), 1),
                "worst": round(min(d), 1),
                "by_m": {lab: round(x, 1) for lab, x in zip(MONTHS, d)},
            }
        summary[name] = s
        line = "/".join(
            str((months.get(lab) or {}).get("eq") or "?") for lab in MONTHS
        )
        print(
            f"\n{name}: {line} sum={s['sum']} chain={s['chain']}",
            flush=True,
        )
        if s.get("delta_vs_ref"):
            print(
                f"  Δref sum={s['delta_vs_ref']['sum']} "
                f"worst={s['delta_vs_ref']['worst']}",
                flush=True,
            )

    out = {
        "note": "sm08L ± bj01_ticker_24h_min_abs=0.10; may25–sep26; not recommend",
        "months": MONTHS,
        "ref_sm08L_trigger_1s": SM08L_REF,
        "knives": {n: extra for n, extra in KNIVES},
        "summary": summary,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
