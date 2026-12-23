# -*- coding: utf-8 -*-
"""After full-window reanchor: patch h60+aixbt block tables into ledger.

h60/aixbt from new keep_trades:
- h60: F_probe_bj01_special_exits_block_vs_base.json by_exit.h60
- aixbt: actual reason=aixbt_exit rows; noblock = path sm+SL+trail after fire
  (no parent without aixbt).
Also fix design blurb '月格待重跑'.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402
from _tmp_special_exit_block_tables import (  # noqa: E402
    MAX_AHEAD_H,
    cf_h60_rest_stack,
    load_bars,
    peak_before_fire,
)

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
LEDGER = FLOW / "F_D_STARS_LEDGER.md"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
OUT_AIXBT = FLOW / "F_probe_bj01_aixbt_exit_block_vs_base.json"
TAG = "A_bj01_sm_slv06_aave"
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR, MIN = 3_600_000, 60_000


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def summarize(rows, reason):
    sb = sum(r["block_pnl"] for r in rows)
    sn = sum(r["noblock_pnl"] for r in rows)
    return {
        "reason": reason,
        "n": len(rows),
        "n_miskill": sum(1 for r in rows if r["tag"] == "miskill"),
        "n_saved": sum(1 for r in rows if r["tag"] == "saved"),
        "n_tie": sum(1 for r in rows if r["tag"] == "tie"),
        "sum_block": round(sb, 2),
        "sum_noblock": round(sn, 2),
        "sum_delta": round(sb - sn, 2),
        "rows": rows,
    }


def table_md(s, note):
    mis = "、".join(r["sym"] for r in s["rows"] if r["tag"] == "miskill") or "无"
    tag_zh = {"saved": "救到", "miskill": "误杀", "tie": "持平"}
    lines = [
        note,
        "",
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


def section_bounds(text, header):
    idx = text.find(header)
    if idx < 0:
        raise SystemExit(f"missing {header}")
    nxt = text.find("\n### ", idx + 1)
    nxt2 = text.find("\n## 摘要", idx + 1)
    ends = [x for x in (nxt, nxt2) if x > 0]
    return idx, min(ends) if ends else len(text)


def patch_section(text, header, table):
    idx, end = section_bounds(text, header)
    body = text[idx:end]
    cut = None
    for m in ("\n口径：", "\n拦住 **", "\n旧松 thr"):
        p = body.find(m)
        if p > 0 and (cut is None or p < cut):
            cut = p
    if cut is None:
        new_body = body.rstrip() + "\n\n" + table + "\n"
    else:
        new_body = body[:cut].rstrip() + "\n\n" + table + "\n"
    return text[:idx] + new_body + text[end:]


def build_aixbt(ib):
    rows = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            if str(t.get("reason")) != "aixbt_exit":
                continue
            inst = str(t["inst"])
            side = str(t.get("side") or "short")
            entry = float(t["entry_px"])
            block_pnl = float(t["pnl"])
            px_ret = float(t.get("px_ret") or 0)
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            fire_bar = (exit_ts // MIN) * MIN
            scale = (block_pnl / px_ret) if abs(px_ret) > 1e-12 else float(t.get("margin") or 0)
            by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
            peak0 = peak_before_fire(by, entry, side, em, fire_bar)
            cf_ret, cf_reason, cf_ts = cf_h60_rest_stack(
                by, entry, side, em, fire_bar, peak0
            )
            noblock_pnl = scale * cf_ret
            if block_pnl > noblock_pnl + 1e-9:
                tag = "saved"
            elif noblock_pnl > block_pnl + 1e-9:
                tag = "miskill"
            else:
                tag = "tie"
            rows.append(
                {
                    "lab": lab,
                    "sym": inst.split("-")[0],
                    "side": side,
                    "entry_bj": t.get("entry_bj"),
                    "block_exit_bj": t.get("exit_bj"),
                    "noblock_exit_bj": bj(cf_ts),
                    "noblock_reason": cf_reason,
                    "block_pnl": round(block_pnl, 2),
                    "noblock_pnl": round(noblock_pnl, 2),
                    "delta": round(block_pnl - noblock_pnl, 2),
                    "tag": tag,
                }
            )
            print(
                f"aixbt {lab} {rows[-1]['sym']} 拦={block_pnl:+.1f} "
                f"不拦={noblock_pnl:+.1f}({cf_reason}) Δ={rows[-1]['delta']:+.1f} {tag}",
                flush=True,
            )
    return summarize(rows, "aixbt_exit")


def ensure_aixbt_header(text: str) -> str:
    if "### aixbt_exit" in text:
        return text
    # insert before h60
    h = "### h60（已在基线·peak0.2%+hold≥40）"
    idx = text.find(h)
    if idx < 0:
        raise SystemExit("no h60 header to insert aixbt before")
    blk = (
        "### aixbt_exit（已在基线）\n\n"
        "只看空单。下面同时成立，就在「首次破 5%」那根已收盘 1 分钟市价平。\n\n"
        "1. 开仓以来有利峰 &lt; **0.6%**。\n"
        "2. 破 5% 前从未收复开仓价。\n"
        "3. **第一次**收盘逆 ≥1% 落在持仓 **[5, 15] 分钟**。\n"
        "4. 前 60 分钟收盘最大逆 ≥ **3.5%**。\n"
        "5. **第一次**收盘逆 ≥ **4.9%** 落在 **[80, 150] 分钟**"
        "（80 分钟前已破过 5% 则整条作废）。\n"
        "6. 开火当根仍红。\n\n"
        "设计时参考：**AIXBT / 2025-01-11**（0 点空，后止损）。"
        "参数：`aixbt_exit=true`。\n\n"
    )
    return text[:idx] + blk + text[idx:]


def main():
    master = json.loads(BLOCK.read_text(encoding="utf-8"))
    h60 = master["by_exit"]["h60"]
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    aixbt = build_aixbt(ib)
    OUT_AIXBT.write_text(
        json.dumps({"note": "wired aixbt_exit fires; noblock=path sm+sl+trail", "by_exit": {"aixbt": aixbt}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    master["by_exit"]["aixbt"] = aixbt
    BLOCK.write_text(json.dumps(master, ensure_ascii=False, indent=2), encoding="utf-8")

    text = LEDGER.read_text(encoding="utf-8")
    text = ensure_aixbt_header(text)
    text = text.replace("月格待按本刀重跑。", "2026-10-23 全窗换锚已写入月格。")
    text = text.replace(
        "拦/不拦表 = aave 栈命中；不拦 = 完整基线 leave-one-out（接线前松 thr 对照表可能仍留在手改台账）。",
        "拦/不拦表 = 换锚后 aave 栈 keep_trades；**不拦 = 完整基线 leave-one-out**"
        "（vh/park4/fade3/act10→ake；wif→act10p70；aave→wifseed；h60/aixbt 无父栈→开火后 sm+SL+trail）。",
    )
    text = patch_section(
        text,
        "### aixbt_exit",
        table_md(
            aixbt,
            note=(
                "口径：换锚后真实 `aixbt_exit` 成交；不拦 = 开火后 shallow_mae+SL+trail"
                "（`F_probe_bj01_aixbt_exit_block_vs_base.json`）。"
            ),
        ),
    )
    # match either header variant
    h60_hdr = "### h60（已在基线·peak0.2%+hold≥40）"
    if h60_hdr not in text:
        h60_hdr = "### h60"
    text = patch_section(
        text,
        h60_hdr if h60_hdr in text else "### h60（已在基线·peak0.2%+hold≥40）",
        table_md(
            h60,
            note=(
                "口径：换锚后真实 `ct_shape` 成交；不拦 = 开火后 shallow_mae+SL+trail"
                "（`F_probe_bj01_special_exits_block_vs_base.json`）。"
            ),
        ),
    )
    LEDGER.write_text(text, encoding="utf-8")
    print(f"h60 n={h60['n']} Δ={h60['sum_delta']:+.1f} mis={h60['n_miskill']}", flush=True)
    print(f"aixbt n={aixbt['n']} Δ={aixbt['sum_delta']:+.1f} mis={aixbt['n_miskill']}", flush=True)


if __name__ == "__main__":
    main()
