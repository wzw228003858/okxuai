# -*- coding: utf-8 -*-
"""Sep26: cut overnight carry — flat_loss_bj_open vs carry (both +h1div). Probe only."""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_head1_h1div_flatloss_sep26.json"

KNIVES: list[tuple[str, dict]] = [
    (
        "A_bj01_h1_carry",
        {
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
        },
    ),
    (
        "A_bj01_h1_flatloss",
        {
            "flat_bj_carry_1h": False,
            "flat_loss_bj_open": True,
        },
    ),
    (
        "A_bj01_h1_nocross",
        {
            # no BJ open flat — hold until SL/trail/div (contrast)
            "flat_bj_carry_1h": False,
            "flat_loss_bj_open": False,
        },
    ),
]


def _last_eq(tag: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def _reason_side(tag: str) -> list[dict]:
    tp = FLOW / f"F_trades_{tag}_{LAB}.json"
    if not tp.exists():
        return []
    trades = json.loads(tp.read_text(encoding="utf-8"))
    bag: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        k = f"{t.get('reason')}|{t.get('side')}"
        bag[k]["n"] += 1
        bag[k]["pnl"] += float(t.get("pnl") or 0)
    out = [
        {"k": k, "n": v["n"], "pnl": round(v["pnl"], 1)}
        for k, v in sorted(bag.items(), key=lambda x: x[1]["pnl"])
    ]
    return out


def _worst_days(tag: str, n: int = 8) -> list[dict]:
    tp = FLOW / f"F_trades_{tag}_{LAB}.json"
    if not tp.exists():
        return []
    trades = json.loads(tp.read_text(encoding="utf-8"))
    by_day: dict[str, float] = defaultdict(float)
    for t in trades:
        by_day[str(t.get("day") or "")] += float(t.get("pnl") or 0)
    return [
        {"day": d, "pnl": round(p, 1)}
        for d, p in sorted(by_day.items(), key=lambda x: x[1])[:n]
    ]


def _run(tag: str, ov_extra: dict) -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": True,
            "keep_trades": True,
        }
    )
    ov.update(ov_extra)
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass
    r = ovn._run_one((tag, "A", LAB, ov, "1m"))
    eq, dd, end = _last_eq(tag)
    skip = int((r or {}).get("n_skip_bj01_h1_h0div") or 0)
    n_carry = int((r or {}).get("n_bj_carry_1h_flat") or 0)
    n_floss = int((r or {}).get("n_bj_open_flat_loss") or 0)
    return {
        "eq": round(eq, 1),
        "dd": round(dd, 2),
        "end": end,
        "n_skip_h1": skip,
        "n_bj_carry": n_carry,
        "n_bj_flat_loss": n_floss,
        "equity_end": (r or {}).get("equity_end"),
        "error": (r or {}).get("error"),
        "reason_side": _reason_side(tag),
        "worst_days": _worst_days(tag),
    }


def main() -> None:
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    results: dict[str, dict] = {}
    for tag, extra in KNIVES:
        print(f"=== {tag} {extra} ===", flush=True)
        row = _run(tag, extra)
        results[tag] = row
        print(
            "eq",
            row["eq"],
            "dd",
            row["dd"],
            "carry",
            row["n_bj_carry"],
            "flatloss",
            row["n_bj_flat_loss"],
            "skip_h1",
            row["n_skip_h1"],
            flush=True,
        )
        print("worst", row["worst_days"][:5], flush=True)

    base_eq = results["A_bj01_h1_carry"]["eq"]
    payload = {
        "note": (
            "sep26 only; stack=head1+h1div(carry/sl/div@H0); "
            "knives: keep carry vs flat_loss_bj_open vs no BJ overnight flat"
        ),
        "ref_h1carry_eq": 310.0,
        "results": results,
        "delta_vs_carry": {
            k: round(v["eq"] - base_eq, 1) for k, v in results.items() if k != "A_bj01_h1_carry"
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\nDELTA vs carry", payload["delta_vs_carry"], "wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
