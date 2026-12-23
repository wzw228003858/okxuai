# -*- coding: utf-8 -*-
"""Patch all special-exit block tables in F_D_STARS_LEDGER from block_vs_base JSON."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
LEDGER = FLOW / "F_D_STARS_LEDGER.md"
SRC = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"

# (json key, header prefix to find)
SECTIONS = [
    ("aixbt", "### aixbt_exit"),
    ("h60", "### h60"),
    ("vh", "### vh"),
    ("park4", "### 4 小时早段高点"),
    ("fade3", "### 2 小时不回头"),
    ("act10", "### act10"),
    ("wif", "### wif"),
    ("aave", "### aave soft8"),
]


def table_md(s: dict) -> str:
    mis = "、".join(r["sym"] for r in s["rows"] if r["tag"] == "miskill") or "无"
    tag_zh = {"saved": "救到", "miskill": "误杀", "tie": "持平"}
    lines = [
        f"拦住 **{s['n']}** 笔。拦合计 **{s['sum_block']:.1f}** / "
        f"不拦合计 **{s['sum_noblock']:.1f}** / Δ **{s['sum_delta']:+.1f}**"
        f"（救到 {s['n_saved']} / 误杀 {s['n_miskill']}）。",
        f"误杀币：{mis}。",
        "",
        "拦与不拦对照（不拦 = 完整基线 leave-one-out 真实出场；误杀 = 拦不如不拦）：",
        "",
        "| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |",
        "|----|----|---:|-----:|------|---:|------|",
    ]
    for r in s["rows"]:
        lines.append(
            f"| {r['lab']} | {r['sym']} | {r['block_pnl']:.1f} | "
            f"{r['noblock_pnl']:.1f} | {r['noblock_reason']} | "
            f"{r['delta']:+.1f} | {tag_zh.get(r['tag'], r['tag'])} |"
        )
    return "\n".join(lines)


def patch_section(text: str, header_prefix: str, table: str) -> str:
    idx = text.find(header_prefix)
    if idx < 0:
        print(f"skip missing {header_prefix}")
        return text
    nxt = text.find("\n### ", idx + 1)
    nxt2 = text.find("\n## 摘要", idx + 1)
    ends = [x for x in (nxt, nxt2) if x > 0]
    end = min(ends) if ends else len(text)
    body = text[idx:end]
    start = body.find("拦住 **")
    if start < 0:
        print(f"skip no 拦住 under {header_prefix}")
        return text
    # drop any 口径 line immediately before 拦住
    pref = body.rfind("\n口径：", 0, start)
    if pref > 0:
        start = pref + 1
    new_body = body[:start] + table + "\n"
    return text[:idx] + new_body + text[end:]


def main() -> None:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    text = LEDGER.read_text(encoding="utf-8")
    for key, hdr in SECTIONS:
        s = d["by_exit"].get(key)
        if not s:
            print(f"no data {key}")
            continue
        text = patch_section(text, hdr, table_md(s))
        print(f"patched {key} n={s['n']} Δ={s['sum_delta']:+.1f} mis={s['n_miskill']}")
    LEDGER.write_text(text, encoding="utf-8")
    print(f"-> {LEDGER}")


if __name__ == "__main__":
    main()
