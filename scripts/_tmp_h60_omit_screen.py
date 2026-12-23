# -*- coding: utf-8 -*-
"""h60 遗漏条件：开火前必须短暂摸过绿峰 + 持仓够久才确认磨底。

完整基线 16 笔 ct_shape 上筛（不拦=block_vs_base noblock）。
禁止全窗。
"""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DIAG = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
OUT = FLOW / "F_probe_bj01_h60_omit_peak_hold_screen.json"

d = json.loads(DIAG.read_text(encoding="utf-8"))
block = json.loads(BLOCK.read_text(encoding="utf-8"))["by_exit"]["h60"]
tag_now = {(r["lab"], r["sym"]): r for r in block["rows"]}

rows = []
for r in d["rows"]:
    meta = tag_now.get((r["lab"], r["sym"]))
    if not meta:
        continue
    rows.append(
        {
            **{k: r.get(k) for k in (
                "lab", "sym", "hold_m", "peak", "mae", "rc", "depth",
                "bounce", "grind", "downs", "net_last", "hi_gap", "mae_gap",
                "net_first15", "ok",
            )},
            "tag": meta["tag"],
            "delta": float(meta["delta"]),
            "block_pnl": float(meta["block_pnl"]),
            "noblock_pnl": float(meta["noblock_pnl"]),
            "noblock_reason": meta["noblock_reason"],
        }
    )

# base loose
base_n = len(rows)
base_mis = sum(1 for r in rows if r["tag"] == "miskill")
base_d = sum(r["delta"] for r in rows)


def apply(pred, name: str) -> dict:
    keep = [r for r in rows if pred(r)]
    n = len(keep)
    mis = [r for r in keep if r["tag"] == "miskill"]
    saved = [r for r in keep if r["tag"] == "saved"]
    killed_mis = [r for r in rows if r["tag"] == "miskill" and not pred(r)]
    lost_saved = [r for r in rows if r["tag"] == "saved" and not pred(r)]
    rate = (len(mis) / n) if n else 0.0
    gate = n >= 5 and rate <= 0.20
    return {
        "name": name,
        "n_fire": n,
        "n_miskill": len(mis),
        "n_saved": len(saved),
        "miskill_rate": round(rate, 4),
        "sum_delta": round(sum(r["delta"] for r in keep), 2),
        "gate_pass": gate,
        "miskill_syms": [f"{r['lab']}:{r['sym']}" for r in mis],
        "killed_miskill": [f"{r['lab']}:{r['sym']}Δ{r['delta']:+.1f}" for r in killed_mis],
        "lost_saved": [f"{r['lab']}:{r['sym']}Δ{r['delta']:+.1f}" for r in lost_saved],
        "kept": [
            {
                "lab": r["lab"],
                "sym": r["sym"],
                "tag": r["tag"],
                "delta": r["delta"],
                "hold_m": r["hold_m"],
                "peak": r["peak"],
            }
            for r in keep
        ],
    }


cands = [
    ("loose_base", lambda r: True),
    ("hold>=40", lambda r: float(r["hold_m"]) >= 40),
    ("peak>=0.002", lambda r: float(r["peak"]) >= 0.002),
    ("peak>=0.003", lambda r: float(r["peak"]) >= 0.003),
    ("peak>=0.002 & hold>=40", lambda r: float(r["peak"]) >= 0.002 and float(r["hold_m"]) >= 40),
    ("peak>=0.003 & hold>=40", lambda r: float(r["peak"]) >= 0.003 and float(r["hold_m"]) >= 40),
    ("peak>=0.002 & hold>=42", lambda r: float(r["peak"]) >= 0.002 and float(r["hold_m"]) >= 42),
    ("hi_gap<=-0.012 & hold>=40", lambda r: float(r["hi_gap"]) <= -0.012 and float(r["hold_m"]) >= 40),
    ("peak>=0.002 & hi_gap<=-0.01 & hold>=40",
     lambda r: float(r["peak"]) >= 0.002 and float(r["hi_gap"]) <= -0.01 and float(r["hold_m"]) >= 40),
]

results = [apply(pred, name) for name, pred in cands]
for r in results:
    g = "PASS" if r["gate_pass"] else "FAIL"
    print(
        f"{r['name']:40} n={r['n_fire']:2} mis={r['n_miskill']} "
        f"rate={r['miskill_rate']:.0%} Δ={r['sum_delta']:+.1f} {g}"
    )
    if r["killed_miskill"]:
        print(f"  kill mis: {r['killed_miskill']}")
    if r["lost_saved"]:
        print(f"  lose sav: {r['lost_saved']}")

payload = {
    "note": (
        "h60 遗漏条件筛：开火时须曾短暂摸绿峰(peak)且持仓够久(hold_m)。"
        "样本=完整基线 aave 栈 ct_shape 16 笔；不拦=leave-one-out 真实出场。"
        "形状叙事：误杀多为从未绿/过早开火后反抽 trail；救到多为短暂绿失败后继续磨。"
    ),
    "base": {
        "n": base_n,
        "n_miskill": base_mis,
        "miskill_rate": round(base_mis / base_n, 4),
        "sum_delta": round(base_d, 2),
        "gate_pass": False,
    },
    "candidates": results,
}
OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"-> {OUT.name}")
