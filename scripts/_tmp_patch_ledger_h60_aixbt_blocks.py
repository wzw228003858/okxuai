# -*- coding: utf-8 -*-
"""Update F_D_STARS_LEDGER.md h60 + aixbt block/noblock tables (section-scoped)."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
LEDGER = FLOW / "F_D_STARS_LEDGER.md"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
DIAG = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
OMIT = FLOW / "F_probe_bj01_h60_omit_peak_hold_screen.json"
AIXBT = FLOW / "F_probe_bj01_aixbt_first5_fullbase.json"
OUT_H60 = FLOW / "F_probe_bj01_h60_peak02_hold40_block_vs_base.json"
OUT_AIXBT = FLOW / "F_probe_bj01_aixbt_exit_block_vs_base.json"

MIN_PEAK = 0.002
MIN_HOLD = 40.0


def summarize(rows: list[dict], reason: str) -> dict:
    sb = sum(float(r["block_pnl"]) for r in rows)
    sn = sum(float(r["noblock_pnl"]) for r in rows)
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


def table_md(s: dict, *, note: str) -> str:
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


def build_h60() -> dict:
    # Prefer already-filtered payload if present; else filter loose L1O.
    if OUT_H60.exists():
        prev = json.loads(OUT_H60.read_text(encoding="utf-8"))
        if prev.get("by_exit", {}).get("h60", {}).get("n") == 8:
            # rebuild fresh from master if master still has loose 16 — check filter
            pass
    block = json.loads(BLOCK.read_text(encoding="utf-8"))["by_exit"]["h60"]
    # If already filtered (n==8), still recompute from diag+loose if we kept loose elsewhere
    # Use diag feats against whatever rows are in block; if block already filtered, OK.
    diag = json.loads(DIAG.read_text(encoding="utf-8"))
    feat = {(r["lab"], r["sym"]): r for r in diag["rows"]}
    # If current block already is the filtered set, keep it; else filter.
    if block.get("filter") == f"peak>={MIN_PEAK} & hold_m>={MIN_HOLD}" and block.get("n") == 8:
        return block
    # May need loose 16 — reload from omit kept list + need full row pnl from a backup
    # The master may already be filtered to 8. Use OUT_H60 if written, or rebuild from
    # omit kept + previous rows embedded in OUT_H60 / omit doesn't have pnl.
    # Fall back: read rows from OUT_H60 if available with n=8
    if OUT_H60.exists():
        h = json.loads(OUT_H60.read_text(encoding="utf-8"))["by_exit"]["h60"]
        if h.get("n") == 8:
            return h
    kept = []
    dropped = []
    for r in block["rows"]:
        f = feat.get((r["lab"], r["sym"]))
        if not f or not f.get("ok"):
            dropped.append(r)
            continue
        peak = float(f.get("peak") or 0)
        hold = float(f.get("hold_m") or 0)
        if peak >= MIN_PEAK - 1e-15 and hold >= MIN_HOLD - 1e-15:
            kept.append({**r, "peak": peak, "hold_m": hold})
        else:
            dropped.append(r)
    s = summarize(kept, "ct_shape")
    s["filter"] = f"peak>={MIN_PEAK} & hold_m>={MIN_HOLD}"
    s["n_dropped_loose"] = len(dropped)
    omit = json.loads(OMIT.read_text(encoding="utf-8"))
    cand = next(c for c in omit["candidates"] if c["name"] == "peak>=0.002 & hold>=40")
    assert s["n"] == cand["n_fire"], (s["n"], cand["n_fire"])
    return s


def build_aixbt() -> dict:
    if OUT_AIXBT.exists():
        prev = json.loads(OUT_AIXBT.read_text(encoding="utf-8")).get("by_exit", {}).get("aixbt")
        if prev and prev.get("n") == 3:
            return prev
    raw = json.loads(AIXBT.read_text(encoding="utf-8"))["variants"]["base_peak06"]
    rows = []
    for r in raw["rows"]:
        rows.append(
            {
                "lab": r["lab"],
                "sym": r["sym"],
                "side": "short",
                "entry_bj": r.get("entry_bj"),
                "block_pnl": round(float(r["block_pnl"]), 2),
                "noblock_pnl": round(float(r["base_pnl"]), 2),
                "noblock_reason": r["base_reason"],
                "delta": round(float(r["delta"]), 2),
                "tag": r["tag"],
                "hold": r.get("hold"),
                "seed": bool(r.get("seed")),
            }
        )
    s = summarize(rows, "aixbt_exit")
    s["note"] = "wired aixbt_exit first5 peak<0.6%; noblock=aave keep_trades"
    return s


def section_bounds(text: str, header: str) -> tuple[int, int]:
    idx = text.find(header)
    if idx < 0:
        raise SystemExit(f"missing {header}")
    nxt = text.find("\n### ", idx + 1)
    nxt2 = text.find("\n## 摘要", idx + 1)
    ends = [x for x in (nxt, nxt2) if x > 0]
    end = min(ends) if ends else len(text)
    return idx, end


def patch_section(text: str, header: str, table: str) -> str:
    idx, end = section_bounds(text, header)
    body = text[idx:end]
    # Keep from header through design/param paragraph; drop old 口径/拦住/table
    # Find last "设计时参考" line end, or last param line before 口径/拦住
    markers = ["\n口径：", "\n拦住 **", "\n旧松 thr"]
    cut = None
    for m in markers:
        p = body.find(m)
        if p > 0 and (cut is None or p < cut):
            cut = p
    if cut is None:
        # append before end
        new_body = body.rstrip() + "\n\n" + table + "\n"
    else:
        new_body = body[:cut].rstrip() + "\n\n" + table + "\n"
    return text[:idx] + new_body + text[end:]


def main() -> None:
    h60 = build_h60()
    aixbt = build_aixbt()
    OUT_H60.write_text(
        json.dumps(
            {
                "note": "h60 peak≥0.2% & hold≥40 filter on loose L1O fires",
                "by_exit": {"h60": h60},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    OUT_AIXBT.write_text(
        json.dumps(
            {"note": aixbt.get("note"), "by_exit": {"aixbt": aixbt}},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    master = json.loads(BLOCK.read_text(encoding="utf-8"))
    master["by_exit"]["h60"] = h60
    master["by_exit"]["aixbt"] = aixbt
    master["stack"] = "aave+vh+park4+fade3+act10+wif+h60_peak02_hold40+aixbt"
    BLOCK.write_text(json.dumps(master, ensure_ascii=False, indent=2), encoding="utf-8")

    text = LEDGER.read_text(encoding="utf-8")
    text = patch_section(
        text,
        "### aixbt_exit（已接线·月格待重跑）",
        table_md(
            aixbt,
            note=(
                "口径：现网 `aixbt_exit`；不拦 = aave keep_trades 真实出场"
                "（`F_probe_bj01_aixbt_exit_block_vs_base.json`）。"
            ),
        ),
    )
    text = patch_section(
        text,
        "### h60（已在基线·peak0.2%+hold≥40）",
        table_md(
            h60,
            note=(
                "口径：现网 **peak≥0.2% 且 hold≥40** 对松 thr 开火集静态过滤"
                "（`F_probe_bj01_h60_peak02_hold40_block_vs_base.json`）；"
                "不拦 = 开火后 shallow_mae+SL+trail 路径近似。"
            ),
        ),
    )
    LEDGER.write_text(text, encoding="utf-8")
    print(f"h60 n={h60['n']} Δ={h60['sum_delta']:+.1f} mis={h60['n_miskill']}", flush=True)
    print(f"aixbt n={aixbt['n']} Δ={aixbt['sum_delta']:+.1f} mis={aixbt['n_miskill']}", flush=True)
    print(f"-> {LEDGER}", flush=True)


if __name__ == "__main__":
    main()
