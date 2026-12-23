# -*- coding: utf-8 -*-
"""Patch F_D_STARS_LEDGER.md special-exit block/noblock tables from fullbase JSON."""
from __future__ import annotations

import json
import re
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
LEDGER = FLOW / "F_D_STARS_LEDGER.md"
SRC = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"

# section headers in ledger after ### title
SECTIONS = [
    ("h60", "### h60（已在基线·松 thr）"),
    ("vh", "### vh（已在基线）"),
    ("park4", "### 4 小时早段高点（已在基线）"),
    ("fade3", "### 2 小时不回头（已在基线）"),
    ("act10", "### act10 过程出场（已在基线）"),
    ("wif", "### wif 过程出场（已在基线）"),
    ("aave", "### aave soft8 过程出场（已在基线）"),
]


def table_block(lab: str, s: dict) -> str:
    mis = "、".join(r["sym"] for r in s["rows"] if r["tag"] == "miskill") or "无"
    lines = [
        f"拦住 **{s['n']}** 笔。拦合计 **{s['sum_block']:.1f}** / 不拦合计 **{s['sum_noblock']:.1f}** / "
        f"Δ **{s['sum_delta']:+.1f}**（救到 {s['n_saved']} / 误杀 {s['n_miskill']}）。",
        f"误杀币：{mis}。",
        "",
        "拦与不拦对照（不拦 = 完整基线 leave-one-out 真实出场；误杀 = 拦不如不拦）：",
        "",
        "| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |",
        "|----|----|---:|-----:|------|---:|------|",
    ]
    for r in s["rows"]:
        tag = {"saved": "救到", "miskill": "误杀", "tie": "持平"}.get(r["tag"], r["tag"])
        lines.append(
            f"| {r['lab']} | {r['sym']} | {r['block_pnl']:.1f} | {r['noblock_pnl']:.1f} | "
            f"{r['noblock_reason']} | {r['delta']:+.1f} | {tag} |"
        )
    return "\n".join(lines)


def main() -> None:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    text = LEDGER.read_text(encoding="utf-8")
    # update blurb under ## 特殊出场
    text = re.sub(
        r"拦/不拦表 = aave 栈命中（口径与第一次进账不完全同一批成交，仅供参考）。",
        "拦/不拦表 = aave 栈命中；**不拦 = 完整基线 leave-one-out 真实出场**"
        "（2026-10-23 起；旧 SL+trail 反事实作废）。h60 无独立无 ct_shape 父栈时，"
        "不拦为开火后 shallow_mae+SL+trail 路径近似。",
        text,
        count=1,
    )
    for lab, header in SECTIONS:
        s = d["by_exit"][lab]
        # find header, then replace from first "拦住" after design ref through table end
        # Structure: header ... 设计时参考... blank ... 拦住... table ... blank ### next
        idx = text.find(header)
        if idx < 0:
            raise SystemExit(f"missing {header}")
        # start at 拦住 after this header
        start = text.find("拦住 **", idx)
        if start < 0:
            raise SystemExit(f"no 拦住 under {lab}")
        # end at next ### or ## 摘要
        nxt = text.find("\n### ", start + 1)
        nxt2 = text.find("\n## 摘要", start + 1)
        end_cands = [x for x in (nxt, nxt2) if x > 0]
        end = min(end_cands) if end_cands else len(text)
        # keep trailing newlines before next header
        new_block = table_block(lab, s) + "\n\n"
        text = text[:start] + new_block + text[end:].lstrip("\n")
        if not text[end:].startswith("\n"):
            # ensure blank line before next section
            pass

    LEDGER.write_text(text, encoding="utf-8")
    print(f"patched {LEDGER}", flush=True)
    for lab, _ in SECTIONS:
        s = d["by_exit"][lab]
        print(
            f"  {lab}: n={s['n']} Δ={s['sum_delta']:+.1f} mis={s['n_miskill']}/{s['n']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
