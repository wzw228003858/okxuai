# -*- coding: utf-8 -*-
"""Print markdown tables from F_probe_bj01_special_exits_block_vs_base.json."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
SRC = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
TAG = {
    "miskill": "误杀",
    "saved": "救到",
    "worse_block": "拦更亏",
}


def main() -> None:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    for lab, s in d["by_exit"].items():
        mis_syms = "、".join(r["sym"] for r in s["rows"] if r["tag"] == "miskill") or "无"
        print(f"## {lab}")
        print(
            f"拦住 **{s['n']}** 笔。拦合计 **{s['sum_block']:.1f}** / "
            f"不拦合计 **{s['sum_noblock']:.1f}** / Δ **{s['sum_delta']:+.1f}**"
            f"（救到 {s['n_saved']} / 误杀 {s['n_miskill']}）。"
        )
        print(f"误杀币：{mis_syms}。")
        print()
        print(
            "拦与不拦对照（不拦 = 完整基线 leave-one-out 真实出场；"
            "误杀 = 拦不如不拦）："
        )
        print()
        print("| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |")
        print("|----|----|---:|-----:|------|---:|------|")
        for r in s["rows"]:
            print(
                f"| {r['lab']} | {r['sym']} | {r['block_pnl']:.1f} | "
                f"{r['noblock_pnl']:.1f} | {r['noblock_reason']} | "
                f"{r['delta']:+.1f} | {TAG.get(r['tag'], r['tag'])} |"
            )
        print()


if __name__ == "__main__":
    main()
