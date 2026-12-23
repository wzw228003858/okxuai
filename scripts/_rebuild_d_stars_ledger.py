#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild Strategy-D 打板台账（F_D_STARS_LEDGER）.

D = 打板基线（bj01 0/1 + mild_thin + 留carry + h1div + blag0.3%/4m + dom2 + skip_dd_6h 10%空 / 多侧 8% + hold15 + sm08L + h60 + vh + park4 + fade3 + act10 + wif + aave soft8 + pnut_exit + fart_exit + bera_exit + cap_exit + dood_exit + 保险柜 f=0.6 + 1m；无双跳；关 peak_stall）。
与 A（ugl_dom）分书分账，避免混在 A 明星表。

Rebuild: python scripts/_rebuild_d_stars_ledger.py
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
LEDGER_JSON = FLOW / "F_D_STARS_LEDGER.json"
LEDGER_MD = FLOW / "F_D_STARS_LEDGER.md"

EQ0 = 500.0

# D 月脊：25年1–12 + 26年1–9（2026-10-18 用户补 25年1–9；此前已有 25Q4）。
MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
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

try:
    from _rebuild_stars_ledger import month_zh  # noqa: E402
except Exception:

    def month_zh(lab: str) -> str:  # type: ignore[misc]
        return lab

# Living variants (cool → display). 按月重开 500。
LIVING = [
    ("bj01_dood", "打板基线"),
]
# 连续一年、不按月重开。不进合计/链式（那两列是月重开口径）。
# 连续年仍为 cap 栈（dood 未重跑连续年）；否则回退 aave / wif / 更旧 h60。
SLEEVE_CONT_CAP = FLOW / "F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json"
SLEEVE_CONT_AAVE = FLOW / "F_probe_bj01_aave_sleeve06_cont_oct25_sep26.json"
SLEEVE_CONT_WIF = FLOW / "F_probe_bj01_wif_sleeve06_cont_oct25_sep26.json"
SLEEVE_CONT_OLD = FLOW / "F_probe_bj01_h60_sleeve06_cont_oct25_sep26.json"
SLEEVE_CONT = (
    SLEEVE_CONT_CAP
    if SLEEVE_CONT_CAP.exists()
    else (
        SLEEVE_CONT_AAVE
        if SLEEVE_CONT_AAVE.exists()
        else (SLEEVE_CONT_WIF if SLEEVE_CONT_WIF.exists() else SLEEVE_CONT_OLD)
    )
)
_MONTH_ISO = {
    "jan25": "2025-01",
    "feb25": "2025-02",
    "mar25": "2025-03",
    "apr25": "2025-04",
    "may25": "2025-05",
    "jun25": "2025-06",
    "jul25": "2025-07",
    "aug25": "2025-08",
    "sep25": "2025-09",
    "oct25": "2025-10",
    "nov25": "2025-11",
    "dec25": "2025-12",
    "jan26": "2026-01",
    "feb26": "2026-02",
    "mar26": "2026-03",
    "apr26": "2026-04",
    "may26": "2026-05",
    "jun26": "2026-06",
    "jul26": "2026-07",
    "aug26": "2026-08",
    "sep26": "2026-09",
}
# Kicked / archive (sidecar still on disk)
KICKED = [
    ("bj01_cap", "已踢无dood过程出场"),
    ("bj01_bera", "已踢无cap过程出场"),
    ("bj01_fart", "已踢无bera过程出场"),
    ("bj01_pnut", "已踢无fart过程出场"),
    ("bj01_aave", "已踢无pnut过程出场"),
    ("bj01_wif", "已踢无aave soft8出场"),
    ("bj01_act10", "已踢无wif过程出场"),
    ("bj01_fade3", "已踢无act10过程出场"),
    ("bj01_park4", "已踢无2小时不回头"),
    ("bj01_vh", "已踢无4小时早段高点"),
    ("bj01_sleeve06", "已踢无vh出场"),
    ("bj01_sm08L", "已踢无保险柜"),
    ("bj01_pre_h60", "已踢无h60提前平"),
    ("bj01_nocarry", "已踢nocarry关跨天carry"),
    ("bj01_dd6L08", "已踢dd6L08无sm08L"),
    ("bj01_hold15", "已踢hold15多侧回撤10%"),
    ("bj01_nopad", "已踢nopad关对面补位"),
    ("bj01_dd6b", "已踢dd6b无hold15"),
    ("bj01_d20", "已踢d20无dd6"),
    ("bj01_blag403", "已踢blag403无dom2"),
    ("bj01_mild_thin", "已踢mild_thin无blag"),
    ("bj01_c1h1", "已踢bare+c1h1对照"),
    ("bj01_head1", "已踢head1双跳"),
    ("bj01_ps60_h1div", "已踢峰停60+禁H1div"),
    ("bj01_ps60", "已踢峰停60"),
    ("bj01_mm03", "已踢劣优0.3"),
    ("bj01_rev", "已踢开板对照"),
]

SEED_MAP = {
    "bj01_dood": FLOW / "F_OLDPATH_BJ01_DOOD_A_SEED.json",
    "bj01_cap": FLOW / "F_OLDPATH_BJ01_CAP_A_SEED.json",
    "bj01_bera": FLOW / "F_OLDPATH_BJ01_BERA_A_SEED.json",
    "bj01_fart": FLOW / "F_OLDPATH_BJ01_FART_A_SEED.json",
    "bj01_pnut": FLOW / "F_OLDPATH_BJ01_PNUT_A_SEED.json",
    "bj01_aave": FLOW / "F_OLDPATH_BJ01_AAVE_A_SEED.json",
    "bj01_wif": FLOW / "F_OLDPATH_BJ01_WIF_A_SEED.json",
    "bj01_act10": FLOW / "F_OLDPATH_BJ01_ACT10_A_SEED.json",
    "bj01_fade3": FLOW / "F_OLDPATH_BJ01_FADE3_A_SEED.json",
    "bj01_vh": FLOW / "F_OLDPATH_BJ01_VH_A_SEED.json",
    "bj01_sm08L": FLOW / "F_OLDPATH_BJ01_SM08L_A_SEED.json",
    "bj01_sleeve06": FLOW / "F_OLDPATH_BJ01_SLEEVE06_A_SEED.json",
    "bj01_pre_h60": FLOW / "F_OLDPATH_BJ01_PRE_H60_A_SEED.json",
    "bj01_nocarry": FLOW / "F_OLDPATH_BJ01_NOCARRY_A_SEED.json",
    "bj01_hold15": FLOW / "F_OLDPATH_BJ01_HOLD15_A_SEED.json",
    "bj01_dd6L08": FLOW / "F_OLDPATH_BJ01_DD6L08_A_SEED.json",
    "bj01_nopad": FLOW / "F_OLDPATH_BJ01_NOPAD_A_SEED.json",
    "bj01_dd6b": FLOW / "F_OLDPATH_BJ01_DD6B_A_SEED.json",
    "bj01_d20": FLOW / "F_OLDPATH_BJ01_D20_A_SEED.json",
    "bj01_blag403": FLOW / "F_OLDPATH_BJ01_BLAG403_A_SEED.json",
    "bj01_c1h1": FLOW / "F_OLDPATH_BJ01_C1H1_A_SEED.json",
    "bj01_mild_thin": FLOW / "F_OLDPATH_BJ01_MILD_THIN_A_SEED.json",
    "bj01_head1": FLOW / "F_OLDPATH_BJ01_HEAD1_A_SEED.json",
    "bj01_ps60_h1div": FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json",
    "bj01_ps60": FLOW / "F_OLDPATH_BJ01_PS60_A_SEED.json",
    "bj01_mm03": FLOW / "F_OLDPATH_BJ01_MM03_A_SEED.json",
    "bj01_rev": FLOW / "F_OLDPATH_BJ01_REV_A_SEED.json",
}

# Overnight tag prefixes used when seed missing
OVN_TAG = {
    "bj01_dood": "A_bj01_sm_slv06_dood",
    "bj01_cap": "A_bj01_sm_slv06_cap",
    "bj01_bera": "A_bj01_sm_slv06_bera",
    "bj01_fart": "A_bj01_sm_slv06_fart",
    "bj01_pnut": "A_bj01_sm_slv06_pnut",
    "bj01_aave": "A_bj01_sm_slv06_aave",
    "bj01_wif": "A_bj01_sm_slv06_wifseed",
    "bj01_act10": "A_bj01_sm_slv06_act10p70",
    "bj01_fade3": "A_bj01_sm_slv06_fade3",
    "bj01_park4": "A_bj01_sm_slv06_park4",
    "bj01_vh": "A_bj01_sm_slv06_vh",
    "bj01_sm08L": "A_bj01_sm_h60",
    "bj01_sleeve06": "A_bj01_sm_slv06",
    "bj01_pre_h60": "A_bj01_sm_nof30",
    "bj01_nocarry": "A_bj01_abl_nocarry",
    "bj01_hold15": "A_bj01_dt_hold15",
    "bj01_dd6L08": "A_bj01_dd6_dd6L08",
    "bj01_nopad": "A_bj01_h15_nopad",
    "bj01_dd6b": "A_bj01_dd6_dd6b",
    "bj01_d20": "A_bj01_dom_d20",
    "bj01_blag403": "A_bj01_bln_blag4_03",
    "bj01_c1h1": "A_bj01_c1h1",
    "bj01_mild_thin": "A_bj01_mild_thin",
    "bj01_head1": "A_bj01_head1",
    "bj01_ps60_h1div": "A_bj01_ps60_h1div",
    "bj01_ps60": "A_bj01_ps60",
    "bj01_mm03": "A_bj01_mm03",
    "bj01_rev": "A_bj01_rev",
}



def _last_eq_dd(path: Path) -> tuple[float, float] | None:
    if not path.exists():
        return None
    last = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if not last:
        return None
    try:
        eq = float(last["已实现权益"])
        dd = float(last.get("累计最大回撤%") or 0.0)
    except Exception:
        return None
    return eq, dd


def _load_variant(cool: str) -> dict[str, dict]:
    """month -> {eq, dd, src[]}"""
    out: dict[str, dict] = {}
    seed_path = SEED_MAP.get(cool)
    if seed_path and seed_path.exists():
        try:
            raw = json.loads(seed_path.read_text(encoding="utf-8"))
            # shape: {star: {cool: {month: cell}}} or {_settings,...}
            for _star, cools in raw.items():
                if _star.startswith("_"):
                    continue
                if not isinstance(cools, dict):
                    continue
                blob = cools.get(cool) if cool in cools else None
                if blob is None and len(cools) == 1:
                    # single cool nested under star
                    blob = next(iter(cools.values()))
                if not isinstance(blob, dict):
                    continue
                for m, cell in blob.items():
                    if m not in MONTHS:
                        continue
                    if isinstance(cell, dict) and "eq" in cell:
                        out[m] = {
                            "eq": float(cell["eq"]),
                            "dd": float(cell["dd"]) if cell.get("dd") is not None else None,
                            "src": list(cell.get("src") or []),
                        }
                    else:
                        try:
                            out[m] = {"eq": float(cell), "dd": None, "src": []}
                        except Exception:
                            pass
        except Exception:
            pass
    tag = OVN_TAG.get(cool) or cool
    for m in MONTHS:
        if m in out:
            continue
        p = FLOW / f"F_overnight_{tag}_{m}_daily.csv"
        got = _last_eq_dd(p)
        if got is None:
            continue
        eq, dd = got
        out[m] = {"eq": eq, "dd": dd, "src": [str(p.relative_to(ROOT)).replace("\\", "/")]}
    return out


def _load_sleeve_cont() -> dict | None:
    if SLEEVE_CONT_CAP.exists():
        path = SLEEVE_CONT_CAP
        kind = "cap"
    elif SLEEVE_CONT_AAVE.exists():
        path = SLEEVE_CONT_AAVE
        kind = "aave"
    elif SLEEVE_CONT_WIF.exists():
        path = SLEEVE_CONT_WIF
        kind = "wif"
    elif SLEEVE_CONT_OLD.exists():
        path = SLEEVE_CONT_OLD
        kind = "old"
    else:
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    src = str(path.relative_to(ROOT)).replace("\\", "/")
    months: dict[str, dict] = {}
    by_month = raw.get("month_end") or {}
    for m, iso in _MONTH_ISO.items():
        cell = by_month.get(iso)
        if not isinstance(cell, dict) or cell.get("eq_total") is None:
            continue
        months[m] = {
            "eq": float(cell["eq_total"]),
            "eq_trade": float(cell.get("eq_trade") or 0),
            "vault": float(cell.get("vault") or 0),
            "dd": float(cell["dd_pct"]) if cell.get("dd_pct") is not None else None,
            "src": [src],
        }
    cool = {
        "cap": "bj01_cap_cont",
        "aave": "bj01_aave_cont",
        "wif": "bj01_wif_cont",
        "old": "bj01_sleeve06_cont",
    }[kind]
    label = {
        "cap": "打板基线连续年",
        "aave": "打板基线连续年（旧aave栈）",
        "wif": "打板基线连续年（旧wif栈）",
        "old": "旧基线连续年（无vh出场）",
    }[kind]
    return {
        "cool": cool,
        "label": label,
        "end_total": float(raw["eq_total_end"]),
        "end_trade": float(raw["eq_trade_end"]),
        "end_vault": float(raw["vault_end"]),
        "dd": float(raw["dd_pct"]) if raw.get("dd_pct") is not None else None,
        "frac": float(raw.get("risk_sleeve_frac") or 0.6),
        "months": months,
        "src": src,
        "is_wif": kind == "wif",
        "is_aave": kind == "aave",
        "is_cap": kind == "cap",
    }


def _sum_chain(months: dict[str, dict]) -> tuple[float | None, float | None]:
    eqs = []
    for m in MONTHS:
        cell = months.get(m)
        if cell and cell.get("eq") is not None:
            eqs.append(float(cell["eq"]))
    if not eqs:
        return None, None
    s = sum(eqs)
    chain = EQ0
    for e in eqs:
        chain *= float(e) / EQ0
    return round(s, 1), round(chain, 1)


def _fmt_cell(cell: dict | None) -> str:
    if not cell or cell.get("eq") is None:
        return "—"
    eq = float(cell["eq"])
    dd = cell.get("dd")
    if dd is None:
        return f"{eq:.1f}"
    return f"{eq:.1f}({float(dd):.1f})"


def build() -> dict:
    living_data: dict[str, dict[str, dict]] = {}
    kicked_data: dict[str, dict[str, dict]] = {}
    for cool, _lab in LIVING:
        living_data[cool] = _load_variant(cool)
    for cool, _lab in KICKED:
        kicked_data[cool] = _load_variant(cool)

    evidence: list[str] = []
    for cool, months in {**living_data, **kicked_data}.items():
        for m, cell in months.items():
            for s in cell.get("src") or []:
                if s not in evidence:
                    evidence.append(s)

    payload = {
        "book": "D",
        "title": "F Strategy D 打板台账",
        "eq0": EQ0,
        "months": list(MONTHS),
        "living": [{"cool": c, "label": lab} for c, lab in LIVING],
        "kicked": [{"cool": c, "label": lab} for c, lab in KICKED],
        "data": living_data,
        "kicked_data": kicked_data,
        "evidence_files": evidence,
        "stack_note": (
            "D=打板基线独立书（与 A ugl_dom 分账）。"
            "唯一在册=打板基线 bj01_dood（0/1点 mild_thin+留carry+h1div+blag0.3%/4m+dom2+skip_dd_6h 空10%/多8%+hold15+sm08L+"
            "h60 peak≥0.2%·hold≥40+vh+park4+fade3+act10+wif+aave soft8+pnut_exit+fart_exit+bera_exit+cap_exit+dood_exit+aixbt_exit+保险柜0.6+1m；无双跳；关峰停；slots6）。"
            "2026-10-29 换锚：+dood_exit v3（空：软峰[1.8%,3)≤15m+mae≥3%+hold[10,40)+mae≥5% rc≤−3%；纸面过门；全窗Δ+328）。"
            "连续年格仍为 cap 栈未重跑。"
            "实盘：recommend_F_D_bj01_ps60_h1div.json / run_live_D.py / 图表 8767。"
            "2026-10-01 从 A 台账拆出。"
        ),
        "recommend": "runs/recommend_F_D_bj01_ps60_h1div.json",
        "continuous": _load_sleeve_cont(),
    }
    return payload


def _block_vs_base_tables() -> dict[str, dict]:
    """拦/不拦对照：`F_probe_bj01_special_exits_block_vs_base.json`（aave keep_trades）。"""
    p = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("by_exit") or {}


def _block_table_lines(lab: str, block: dict[str, dict]) -> list[str]:
    """Markdown 对照表：拦=实际特殊出场；不拦=触发后仅 SL10%+trail(a3g05) 反事实。

    合格：拦 ≥ 不拦。误杀 = Δ<0（拦不如不拦，含不拦仍亏但亏得更少）。
    """
    s = block.get(lab)
    if not s:
        return ["", "（尚无拦/不拦对照，先跑 `scripts/_tmp_special_exit_block_tables.py`。）", ""]
    tag_zh = {"miskill": "误杀", "saved": "救到", "tie": "持平", "worse_block": "误杀"}
    mis = [r["sym"] for r in s["rows"] if r.get("tag") in ("miskill", "worse_block")]
    mis_s = "、".join(mis) if mis else "无"
    n_mis = int(s.get("n_miskill") or 0) + int(s.get("n_worse_block") or 0)
    lines = [
        "",
        (
            f"拦住 **{s['n']}** 笔。拦合计 **{s['sum_block']:+.1f}** / "
            f"不拦合计 **{s['sum_noblock']:+.1f}** / Δ **{s['sum_delta']:+.1f}**"
            f"（救到 {s['n_saved']} / 误杀 {n_mis}）。"
        ),
        f"误杀币：{mis_s}。",
        "",
        "拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；"
        "误杀 = 拦不如不拦，须拦≥不拦才合格）：",
        "",
        "| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |",
        "|----|----|---:|-----:|------|---:|------|",
    ]
    for r in s["rows"]:
        lines.append(
            f"| {r['lab']} | {r['sym']} | {r['block_pnl']:+.1f} | "
            f"{r['noblock_pnl']:+.1f} | {r['noblock_reason']} | "
            f"{r['delta']:+.1f} | {tag_zh.get(r['tag'], r['tag'])} |"
        )
    lines.append("")
    return lines


def _special_exit_lines() -> list[str]:
    """形状平仓。h60 / vh / park4 / fade3 / act10 / wif / aave / pnut / fart / bera 在打板基线。"""
    block = _block_vs_base_tables()
    lines = [
        "## 特殊出场",
        "",
        "下面多单形状平仓和止损、移动止损分开，都已经在打板基线里。"
        "h60 现为 **peak≥0.2% 且 hold≥40**（`ct_shape_min_peak=0.002` / `ct_shape_min_hold_min=40`）。"
        "2026-10-22 曾试 mae5.5%+bounce5% 全窗 16484，已弃。",
        "拦/不拦表 = 换锚前父栈 keep_trades；**不拦 = 完整基线 leave-one-out**；"
        "**拦 PnL 须带杠杆**（`pnl/px_ret×fire_rc`，禁止无杠杆 margin×rc）。"
        "设计时参考 = 当时对着哪一天哪个币抠出来的形状（不是全窗命中名单）。",
        "",
        "### h60（已在基线·peak0.2%+hold≥40）",
        "",
        "只看多单。持仓已满 **40** 分钟、还不到 60 分钟，下面同时成立，就在这根已收盘 1 分钟平掉。",
        "",
        "1. 开仓以来最高浮盈曾 ≥ **0.2%**，且仍不到 1%。",
        "2. 最近 30 根 1 分钟的收盘都在开仓价下方，这 30 根的最高价也都没有碰到开仓价。",
        "3. 这 30 根里，收盘相对开仓价至少亏 1% 的状态一直没有断。",
        "4. 开仓以来最大回撤至少 **3%**，当前这根收盘至少亏 3%。",
        "5. 最近 30 根里，收盘比上一根低的步数不少于 15。整段净跌至少 1%，后一半再净跌至少 2%。",
        "",
        "设计时参考：**CT / 2026-10-15**（实盘 1 点多；规则名 ct_shape）。"
        "参数：`ct_shape_min=30` / `min_peak=0.002` / `min_hold_min=40` / `max_hold_min=60` / "
        "`min_mae=0.03` / `net_last=0.02` / `no_touch`。月格待按本刀重跑。",
        "",
    ]
    lines.extend(_block_table_lines("h60", block))
    lines.extend(
        [
            "### vh（已在基线）",
            "",
            "只看多单。开仓小时的下一小时，最后一根已收盘 1 分钟上，下面六条同时成立才平。",
            "",
            "1. 开仓前 60 分钟或 90 分钟涨至少 5%。",
            "2. 开仓价离那个窗口的高点不超过 0.5%。",
            "3. 开仓后第 15 分钟的收盘低于开仓价。",
            "4. 开仓后 90 分钟内的峰值不到 3%。",
            "5. 第 15 分钟之后到第 90 分钟，最好的影线不超过 +0.5%。",
            "6. 开仓那一小时收阴，而且下一小时的收盘仍低于该小时的收盘。",
            "",
            "设计时参考：**VIRTUAL / 2025-01-07**（0 点多，后止损约 −131）。",
        ]
    )
    lines.extend(_block_table_lines("vh", block))
    lines.extend(
        [
            "### 4 小时早段高点（已在基线）",
            "",
            "只看多单。从开仓所在的那一分钟起满 4 小时，这笔还开着，下面四条同时成立，就在这根已收盘 1 分钟平掉。",
            "",
            "1. 开仓后前 30 分钟的最高价，相对开仓价在 +1% 到 +3% 之间。",
            "2. 满 4 小时时，这段的最高价仍是那一个，后面没有再创新高。",
            "3. 这 4 小时 ETH 的 1 分钟收盘没有下跌（这段收盘不低于起点收盘）。",
            "4. 最后这一小时里，1 分钟收盘往下走的步数不少于 30。",
            "",
            "设计时参考：**CRV / 2025-01-20**（0 点多，后止损约 −200；red60=30 落在这单自己的步数上）。",
        ]
    )
    lines.extend(_block_table_lines("park4", block))
    lines.extend(
        [
            "### 2 小时不回头（已在基线）",
            "",
            "只看多单。开仓小时的下一小时，最后一根已收盘 1 分钟上，下面四条同时成立才平。1:00 开仓就在 2:59 这根收盘平。",
            "",
            "1. 开仓后第 15 分钟的收盘低于开仓价。",
            "2. 开仓到这根为止，峰值在 +1% 到 +3% 之间。",
            "3. 第 15 分钟之后到这根，最好的影线仍低于开仓价 1%。",
            "4. 开仓那一小时收阴，而且下一小时的收盘仍低于该小时的收盘。",
            "",
            "设计时参考（同盘筛完只剩这三单）：**VIRTUAL / 2025-01-08**、**NOT / 2025-02-14**、**CORE / 2025-12-15**。",
        ]
    )
    lines.extend(_block_table_lines("fade3", block))
    lines.extend(
        [
            "### act10 过程出场（已在基线）",
            "",
            "只看多单。事件触发，不是固定满 10 小时才判。下面同时成立才平；峰值一旦≥2% 则这条作废。",
            "",
            "1. 开仓后前 2 小时内出现软峰，峰值在 +1% 到 +2%。",
            "2. 峰后至少阴跌 4 小时；期间最深≤−2%，收盘≤−2% 的分钟数≥70，才认反抽窗口。",
            "3. 反抽时最高价回到开仓附近（−1%～+1%）。",
            "4. 之后再阴跌至少 1 小时，且红分≥52%。",
            "5. 当前收盘不高于开仓前 60 分钟开盘×1.002，且相对开仓至少亏 2%。",
            "6. 峰值未被收复。",
            "",
            "设计时参考：**ACT / 2025-01-13**（0 点多，后止损）。",
        ]
    )
    lines.extend(_block_table_lines("act10", block))
    lines.extend(
        [
            "### wif 过程出场（已在基线）",
            "",
            "只看多单。事件触发。下面同时成立才平；峰值一旦≥0.5% 或曾收复则这条作废。",
            "",
            "1. 开仓后首小时 MAE≥3%。",
            "2. 首次触及 MAE≥3% 之后，再磨至少 600 分钟。",
            "3. 全程峰值仍 <0.5%。",
            "4. 当前 MAE≥6%。",
            "5. 仍红（收盘仍低于开仓价）。",
            "6. 从未收复开仓价。",
            "",
            "设计时参考：**WIF / 2025-01-01**（1 点多）。",
        ]
    )
    lines.extend(_block_table_lines("wif", block))
    lines.extend(
        [
            "### aave soft8 过程出场（已在基线）",
            "",
            "只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 则这条作废。",
            "",
            "1. 开仓后前 2 小时内软峰≥1%，且**首次**摸到 1% 的持仓分钟数≥8（软峰计时从路径 0 走，不用 trail 已抬峰）。",
            "2. 持仓已满 4 小时。",
            "3. 全程路径峰值仍 <3%。",
            "4. 当前收盘相对开仓 ≤−5%，且仍红。",
            "5. 首次收盘≤−1% 之后，从未收复开仓价。",
            "",
            "设计时参考：**AAVE / 2025-01-20**（1 点多，后止损）。",
        ]
    )
    lines.extend(_block_table_lines("aave", block))
    lines.extend(
        [
            "### pnut 过程出场（已在基线）",
            "",
            "只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 或首触1%过晚则作废。",
            "",
            "1. 开仓后前 2 小时内软峰≥1%，且**首次**摸到 1% 的持仓分钟数≤15。",
            "2. 全程路径峰值仍 <3%。",
            "3. 先摸 MAE≥3% 之后，收盘曾 >−2%（ease）。",
            "4. **首次**摸 MAE≥5% 时持仓已 ≥600 分钟，且当根仍红 → 市价平。",
            "5. 不因回到开仓价作废（有别于 aave）。",
            "",
            "设计时参考：**PNUT / 2025-01-13**（0 点多，后止损）。"
            "参数：`pnut_exit=true`。纸面筛须带杠杆；全窗 jan25–sep26 合计 17543.6（vs 无 pnut 17350.4）。",
        ]
    )
    lines.extend(_block_table_lines("pnut", block))
    lines.extend(
        [
            "### fart 过程出场（已在基线）",
            "",
            "只看多单。事件触发。下面同时成立才平；峰值一旦≥1% 或 mae3 后再缓则作废。",
            "",
            "1. 开仓以来最高浮盈曾 ≥ **0.5%**，且始终 <1%。",
            "2. 首 60 分钟内 MAE 曾 ≥2%。",
            "3. 摸 MAE≥2% 之后，收盘曾 >−1%（缓）。",
            "4. 摸 MAE≥3% 之后至开火，收盘从未 >−1.5%（禁再缓）。",
            "5. 持仓 ≥60 分钟，MAE≥5% 且收盘 rc≤−5% 仍红 → 市价平。",
            "",
            "设计时参考：**FARTCOIN / 2025-02-23**（0 点多，后止损）。"
            "参数：`fart_exit=true`。"
            "纸面筛（不拦=pnut keep_trades，拦带杠杆）n=5 误杀20% 过门；"
            "全窗 jan25–sep26 合计 **17682.7**（vs 无 fart 17543.6，Δ+139.1）。",
        ]
    )
    lines.extend(_block_table_lines("fart", block))
    lines.extend(
        [
            "### bera 过程出场（已在基线）",
            "",
            "只看空单。事件触发。下面同时成立才平；峰≥0.4%、soft后mae≥4.5%、deep分钟>25 则作废。",
            "",
            "1. 首 60 分钟 MAE ≥3%。",
            "2. 全程峰值仍 <0.4%。",
            "3. 摸 MAE≥3% 后持仓≥30，收盘 rc>−2% 记 soft；soft 还必须落在持仓 90–120 分钟。",
            "4. soft 之后 mae 一旦≥4.5% 作废；rc≤−3% 的分钟累计 ≤25。",
            "5. 持仓≥120 且 soft 后≥30 分钟，mae∈[3%,4.5) 且 rc≤−2% → 市价平。",
            "",
            "设计时参考：**BERA / 2025-02-09**（1 点空，后止损）。"
            "参数：`bera_exit=true`。"
            "纸面筛 n=3 误杀0%（**未过门 n&lt;5**）；用户 2026-10-26 定点上线。"
            "全窗月格见 cool `bj01_bera`。",
        ]
    )
    lines.extend(_block_table_lines("bera", block))
    lines.extend(
        [
            "### cap 过程出场（已在基线）",
            "",
            "只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 则作废。",
            "",
            "1. 开仓以来影线峰 ∈ **[2%, 3%)**。",
            "2. 峰出现之后，1m 收盘曾回到 **≥ +1%**。",
            "3. 持仓分钟 ∈ **[35, 65)**。",
            "4. MAE≥5% 且收盘 rc≤−5% 仍红 → 市价平。",
            "",
            "设计时参考：**CAP / 2026-10-26**（0 点多，后止损）。"
            "参数：`cap_exit=true`。"
            "纸面筛（不拦=fart keep_trades，拦带杠杆）n=6 误杀16.7% 过门；"
            "全窗月格见 cool `bj01_cap`。",
        ]
    )
    lines.extend(_block_table_lines("cap", block))
    lines.extend(
        [
            "### dood 过程出场（已在基线）",
            "",
            "只看空单。事件触发。下面同时成立才平；峰值一旦≥3% 则作废。",
            "",
            "1. 开仓以来影线峰 ∈ **[1.8%, 3%)**，且峰出现时刻 ≤ **15** 分钟。",
            "2. 峰出现之后，MAE 曾 ≥ **3%**。",
            "3. 持仓分钟 ∈ **[10, 40)**。",
            "4. MAE≥5% 且收盘 rc≤−3% 仍红 → 市价平。",
            "",
            "设计时参考：**DOOD / 2026-10-27**（0 点空，后止损）。"
            "参数：`dood_exit=true`。"
            "纸面筛（不拦=cap keep_trades，拦带杠杆）n=5 误杀20% 过门；"
            "全窗 jan25–sep26 合计 **18506.1**（vs 无 dood 18178.1，Δ+328；最差月 aug25 −32.9）。"
            "全窗月格见 cool `bj01_dood`。",
        ]
    )
    lines.extend(_block_table_lines("dood", block))
    return lines


def render_md(payload: dict) -> str:
    lines: list[str] = []
    lines.append("# F Strategy D 打板台账")
    lines.append("")
    lines.append(
        "复利种子 500。**与 A 分书**：本表只记打板（bj01），不含 ugl_dom。"
    )
    lines.append(
        "格内：**末期权益(最大回撤%)**。合计 = 各月末期相加；链式复利 = 500×Π(月末/500)。"
    )
    lines.append("")
    living_labs = ", ".join(x["label"] for x in payload["living"])
    kicked_labs = ", ".join(x["label"] for x in payload["kicked"])
    lines.append(f"**在册**：{living_labs or '（无）'}")
    lines.append(f"**已踢**：{kicked_labs or '（无）'}")
    lines.append(f"**栈备注**：{payload.get('stack_note') or '—'}")
    lines.append(f"**实盘**：`{payload.get('recommend')}`")
    lines.append("")
    lines.extend(_special_exit_lines())
    lines.append("")

    lines.append("## 摘要（合计 / 链式复利）")
    lines.append("")
    lines.append("| 变体 | 合计 | 链式复利 |")
    lines.append("|------|------:|------:|")
    for item in payload["living"]:
        cool, lab = item["cool"], item["label"]
        s, ch = _sum_chain((payload.get("data") or {}).get(cool) or {})
        lines.append(
            f"| {lab} | {s if s is not None else '—'} | {ch if ch is not None else '—'} |"
        )
    lines.append("")

    cont_sum = payload.get("continuous")
    if cont_sum:
        lines.append("## 连续年（不进上面的合计/链式）")
        lines.append("")
        lines.append("| 变体 | 年末总权益 | 交易本金 | 保险柜 | 自年初最大回撤% |")
        lines.append("|------|----------:|--------:|------:|----------------:|")
        lines.append(
            f"| {cont_sum['label']} | {cont_sum['end_total']:.1f} | {cont_sum['end_trade']:.1f} | "
            f"{cont_sum['end_vault']:.1f} | {cont_sum['dd']:.1f} |"
        )
        lines.append("")

    # Half-year chunks like A
    chunks: list[list[str]] = []
    cur: list[str] = []
    for m in MONTHS:
        cur.append(m)
        if len(cur) == 6:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)

    for ch in chunks:
        title = f"{month_zh(ch[0])}–{month_zh(ch[-1])}"
        lines.append(f"## 月表 {title}")
        lines.append("")
        header = "| 变体 | " + " | ".join(month_zh(m) for m in ch) + " |"
        sep = "|------|" + "|".join(["------:"] * len(ch)) + "|"
        lines.append(header)
        lines.append(sep)
        for item in payload["living"]:
            cool, lab = item["cool"], item["label"]
            months = (payload.get("data") or {}).get(cool) or {}
            cells = " | ".join(_fmt_cell(months.get(m)) for m in ch)
            lines.append(f"| {lab} | {cells} |")
        lines.append("")

    cont = payload.get("continuous")
    if cont and cont.get("months"):
        if cont.get("is_cap"):
            lines.append("## 打板基线连续年月末路径")
            cont_note = (
                f"同一打板栈（cap + bera + fart + pnut + aave + h60 peak≥0.2%·hold≥40 + aixbt）"
                f"+ 保险柜 f={cont['frac']:g}，"
                "种子 500 从 2025-10-01 连续放到 2026-10-01，月与月之间不重开。"
                "格内是月末**总权益**。括号回撤从这一年起点累计，不能和上面按月重开的回撤比。"
            )
        elif cont.get("is_aave"):
            lines.append("## 打板基线连续年月末路径（仍为 aave 栈；cap 未重跑）")
            cont_note = (
                f"同一打板栈（aave + h60 peak≥0.2%·hold≥40 + aixbt）+ 保险柜 f={cont['frac']:g}，"
                "种子 500 从 2025-10-01 连续放到 2026-10-01，月与月之间不重开。"
                "格内是月末**总权益**。括号回撤从这一年起点累计，不能和上面按月重开的回撤比。"
                "（连续年数字仍是 aave 换锚后栈，尚未按 cap 重跑。）"
            )
        elif cont.get("is_wif"):
            lines.append("## 打板基线连续年月末路径（仍为 wif 栈；aave 未重跑）")
            cont_note = (
                f"同一打板栈 + 保险柜 f={cont['frac']:g}，种子 500 从 2025-10-01 连续放到 2026-10-01，月与月之间不重开。"
                "格内是月末**总权益**。括号回撤从这一年起点累计，不能和上面按月重开的回撤比。"
                "（连续年数字仍是 wif 换锚后栈，尚未按 aave soft8 重跑。）"
            )
        else:
            lines.append("## 旧基线连续年月末路径（无 vh 出场，wif 连续年未产出前暂留）")
            cont_note = (
                f"同一打板栈 + 保险柜 f={cont['frac']:g}，种子 500 从 2025-10-01 连续放到 2026-10-01，月与月之间不重开。"
                "格内是月末**总权益**。括号回撤从这一年起点累计，不能和上面按月重开的回撤比。"
            )
        lines.append("")
        lines.append(cont_note)
        lines.append("")
        lines.append(
            f"年末总权益 **{cont['end_total']:.1f}** = 交易本金 {cont['end_trade']:.1f} + 保险柜 {cont['end_vault']:.1f}，"
            f"自年初累计最大回撤 {cont['dd']:.1f}%。"
        )
        lines.append("")
        for ch in chunks:
            if not any((cont["months"] or {}).get(m) for m in ch):
                continue
            title = f"{month_zh(ch[0])}–{month_zh(ch[-1])}"
            lines.append(f"### 连续年末总权益 {title}")
            lines.append("")
            header = "| 变体 | " + " | ".join(month_zh(m) for m in ch) + " |"
            sep = "|------|" + "|".join(["------:"] * len(ch)) + "|"
            lines.append(header)
            lines.append(sep)
            cells = " | ".join(_fmt_cell(cont["months"].get(m)) for m in ch)
            lines.append(f"| {cont['label']} | {cells} |")
            lines.append("")

    # Kicked appendix
    if payload.get("kicked"):
        lines.append("## 已踢（附录）")
        lines.append("")
        # Prefer months that have any kicked data
        used = [m for m in MONTHS if any(
            ((payload.get("kicked_data") or {}).get(c["cool"]) or {}).get(m)
            for c in payload["kicked"]
        )]
        if not used:
            used = [m for m in MONTHS if m.endswith("26")][:8]
        header = "| 变体 | " + " | ".join(month_zh(m) for m in used) + " |"
        sep = "|------|" + "|".join(["------:"] * len(used)) + "|"
        lines.append(header)
        lines.append(sep)
        for item in payload["kicked"]:
            cool, lab = item["cool"], item["label"]
            months = (payload.get("kicked_data") or {}).get(cool) or {}
            cells = " | ".join(_fmt_cell(months.get(m)) for m in used)
            lines.append(f"| {lab} | {cells} |")
        lines.append("")

    lines.append("## 证据索引（有数格）")
    lines.append("")
    lines.append("| 变体 | 月 | 权益 | 来源 |")
    lines.append("|------|----|---:|------|")
    for item in payload["living"] + payload["kicked"]:
        cool, lab = item["cool"], item["label"]
        blob = (payload.get("data") if item in payload["living"] else payload.get("kicked_data")) or {}
        months = blob.get(cool) or {}
        for m in MONTHS:
            cell = months.get(m)
            if not cell:
                continue
            srcs = cell.get("src") or ["—"]
            lines.append(
                f"| {lab} | {month_zh(m)} | {float(cell['eq']):.1f} | `{srcs[0]}` |"
            )
    cont = payload.get("continuous")
    if cont:
        for m in MONTHS:
            cell = (cont.get("months") or {}).get(m)
            if not cell:
                continue
            lines.append(
                f"| {cont['label']} | {month_zh(m)} | {float(cell['eq']):.1f} | `{cont['src']}` |"
            )
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    payload = build()
    LEDGER_JSON.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    LEDGER_MD.write_text(render_md(payload), encoding="utf-8")
    print("Wrote", LEDGER_MD)
    print("Wrote", LEDGER_JSON)
    for item in payload["living"]:
        s, ch = _sum_chain((payload.get("data") or {}).get(item["cool"]) or {})
        print(f"  {item['label']}: sum={s} chain={ch}")


if __name__ == "__main__":
    main()
