# -*- coding: utf-8 -*-
"""Retag existing block_vs_base JSON: 误杀 = Δ<0 (拦不如不拦)."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
SRC = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"


def main() -> None:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    d["note"] = (
        "2026-10-22 各特殊出场拦/不拦对照（aave 基线 keep_trades）。"
        "拦=实际特殊出场 pnl；不拦=触发后仅 SL10%+trail(a3g05) 反事实。"
        "误杀=拦不如不拦(Δ<0)；救到=拦更好(Δ>0)。合格刀须拦≥不拦。"
    )
    for lab, s in d["by_exit"].items():
        for r in s["rows"]:
            b, n = float(r["block_pnl"]), float(r["noblock_pnl"])
            if b > n + 1e-9:
                r["tag"] = "saved"
            elif n > b + 1e-9:
                r["tag"] = "miskill"
            else:
                r["tag"] = "tie"
        s["n_miskill"] = sum(1 for r in s["rows"] if r["tag"] == "miskill")
        s["n_saved"] = sum(1 for r in s["rows"] if r["tag"] == "saved")
        s["n_tie"] = sum(1 for r in s["rows"] if r["tag"] == "tie")
        s.pop("n_worse_block", None)
        mis = [r["sym"] for r in s["rows"] if r["tag"] == "miskill"]
        print(
            f"{lab:6} n={s['n']} Δ={s['sum_delta']:+.1f} "
            f"saved={s['n_saved']} miskill={s['n_miskill']} {mis}"
        )
    SRC.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {SRC.name}")


if __name__ == "__main__":
    main()
