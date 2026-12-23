# -*- coding: utf-8 -*-
"""Retag block tables if needed, rebuild ledger, patch h60 special-exit note."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
PROBE = FLOW / "F_probe_bj01_aave_exit_jan25_sep26.json"


def main() -> None:
    d = json.loads(BLOCK.read_text(encoding="utf-8"))
    d["note"] = (
        "2026-10-22 全窗换锚后拦/不拦（aave keep_trades，h60 mae5.5%+bounce5%）。"
        "误杀=拦不如不拦(Δ<0)；合格须拦≥不拦。"
    )
    print("--- special exits ---")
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
        mis = [r["sym"] for r in s["rows"] if r["tag"] == "miskill"]
        print(
            f"{lab:6} n={s['n']:2} Δ={s['sum_delta']:+8.1f} "
            f"saved={s['n_saved']} mis={s['n_miskill']} {mis}"
        )
    BLOCK.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    h60 = d["by_exit"]["h60"]
    mis_s = "、".join(r["sym"] for r in h60["rows"] if r["tag"] == "miskill") or "无"
    keep_s = "、".join(r["sym"] for r in h60["rows"] if r["tag"] == "saved") or "无"

    rebuild = ROOT / "scripts" / "_rebuild_d_stars_ledger.py"
    txt = rebuild.read_text(encoding="utf-8")
    old = (
        "2026-10-22 收紧：`ct_shape_min_mae=0.055` / `ct_shape_max_bounce=0.05`。"
        "keep_trades 重筛：旧 16 笔留 5（ANIME AVNT ASTER MERL RIVER），误杀 0，Δ+210；其它多单无新触发。"
    )
    new = (
        f"2026-10-22 收紧并全窗换锚：`ct_shape_min_mae=0.055` / `ct_shape_max_bounce=0.05`。"
        f"全窗命中 **{h60['n']}** 笔（救到 {h60['n_saved']}：{keep_s}；"
        f"误杀 {h60['n_miskill']}：{mis_s}；Δ {h60['sum_delta']:+.1f}）。"
        f"收紧后部分单会拖到 thr 达标再触发，仍可能误杀。"
    )
    if old in txt:
        rebuild.write_text(txt.replace(old, new), encoding="utf-8")
        print("patched h60 special-exit note", flush=True)
    else:
        print("WARN: h60 note snip missing", flush=True)

    subprocess.check_call([sys.executable, str(rebuild)], cwd=str(ROOT))
    probe = json.loads(PROBE.read_text(encoding="utf-8"))
    print(
        f"ledger sum={probe.get('sum_eq')} chain={probe.get('chain')} "
        f"vs old Δ={probe.get('sum_delta')}",
        flush=True,
    )


if __name__ == "__main__":
    main()
