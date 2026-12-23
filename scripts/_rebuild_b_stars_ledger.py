#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild Strategy-B stars ledger (F_B_STARS_LEDGER).

True inverse insurance (2026-09-22 reset):
  - Align against A's short exposure / flip-long failure (NOT thr03 A-derivative)
  - Crash months: need B > A (HELP); full |A| cover = STRONG only
  - A-win months: soft drag ok; COST (eq < EQ0-250) expensive
  - Old thr03 star t03_a7g15 migrated to Strategy C (A supplement)

Rebuild: python scripts/_rebuild_b_stars_ledger.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
LEDGER_JSON = FLOW / "F_B_STARS_LEDGER.json"
LEDGER_MD = FLOW / "F_B_STARS_LEDGER.md"

EQ0 = 500.0
# Prefer same month spine as A ledger
try:
    from _rebuild_stars_ledger import MONTHS as A_MONTHS  # noqa: E402
    from _rebuild_stars_ledger import month_zh  # noqa: E402

    MONTHS = list(A_MONTHS)
except Exception:
    MONTHS = [
        "sep25",
        "oct25",
        "nov25",
        "dec25",
        "jan26",
        "feb26",
        "mar26",
        "apr26",
        "jun26",
        "jul26",
        "aug26",
    ]

    def month_zh(lab: str) -> str:  # type: ignore[misc]
        zh = {
            "sep25": "25年9月",
            "oct25": "25年10月",
            "nov25": "25年11月",
            "dec25": "25年12月",
            "jan26": "26年1月",
            "feb26": "26年2月",
            "mar26": "26年3月",
            "apr26": "26年4月",
            "jun26": "26年6月",
            "jul26": "26年7月",
            "aug26": "26年8月",
        }
        return zh.get(lab, lab)

# A anchors (a5g05_cs2_mfb10) — used for B insurance contrast
A_EQ = {
    "sep25": 909.5,
    "oct25": 5663.2,
    "nov25": 715.1,
    "dec25": 633.5,
    "jan26": 456.7,
    "feb26": 3717.3,
    "mar26": 548.6,
    "apr26": 545.6,
    "jun26": 152.84,
    "jul26": 594.2,  # A a5g05_cs2_mfb10 stars_jul26
    "aug26": 336.6,  # A a5g05_cs2_mfb10 stars_aug26（亏月）
}
# Legacy full-cover cuts — STRONG badge only (not hard PASS)
JUN_STRONG = EQ0 + (EQ0 - A_EQ["jun26"])  # ≈847.2
AUG_STRONG = EQ0 + (EQ0 - A_EQ["aug26"])  # ≈663.4
BE_CUT = EQ0  # optional badge, not required
# Soft drag on A-win months: warn if B < EQ0 - DRAG_SOFT; hard catastrophe floor
DRAG_SOFT = 150.0  # eq < 350 → DRAG warn
DRAG_HARD = 250.0  # eq < 250 → too expensive (kick/auto)

CRASH_MONTHS = ("jun26", "aug26", "jan26")  # A-loss style months when known


def _a_mode(lab: str) -> str:
    a = A_EQ.get(lab)
    if a is None:
        return "unknown"
    pnl = a - EQ0
    if pnl < 0:
        return "a_loss"
    if pnl > 0:
        return "a_win"
    return "flat"


def _strong_cut(lab: str) -> float | None:
    """Full |A| cover — reference only."""
    a = A_EQ.get(lab)
    if a is None:
        return None
    pnl = a - EQ0
    if pnl < 0:
        return EQ0 - pnl
    return None


def _crash_help(b_eq: float, lab: str) -> bool:
    a = A_EQ.get(lab)
    if a is None:
        return False
    return b_eq > a + 1e-9


# User + auto kicks. Crash SYNC (B<=A on jun/aug) auto-kicked in build().
# Do NOT kick for A-win break-even fail or Apr soft drag.
KICKED: list[str] = [
    # 已迁 C（A补充，非本台账在册）
    "t03_a7g15",
    "thr03_flong_dsl2",
    # 崩月 SYNC / 假保险（B≤A 或明显跟着挖坑）
    "hb_count",
    "hour_btc0",
    "hb_keep",
    "hour_green_ll",
    "hour_btc05",
    "band_hs_s03",
    "band_s03",
    "hedge_avg_t03",
    "flip_prior0",
    "split_t05",
    "t03_notight",
    "thr03_only",
    "t03_a5g15",
    "t03_avg",
    "t03_nfl",
    "t03_a5g10_nfl",
    "t04_a5g10",
    "t03_a5g15_nfl_avg",
    "t03",
    "t03_a5g10",
    "t02_a5g10",
    "ref_thr03_flong",
    "thr03_flong",
    "thr03_flong_a5g10",
    "thr03_flong_mfb10",
    "thr03_flong_nfc",
    "thr03_flong_nomf",
    # b2 独立结构批（旧满额门下 SYNC）
    "flip0",
    "flip05",
    "block_su0",
    "block_su05",
    "hour_green",
    "soft_flip",
    "soft_flip_both",
    "hb_count",
    "band_s03",
    "band_hs",
    "split05",
]

# Living B = inverse/long insurance only (binv* overnight). Empty until a star PASSes.
# Historical thr03 / b1 / b2 names stay in KICKED for ingest display.
ACTIVE_B_STARS: list[str] = [
    # filled by overnight autonomy when crash HELP + not COST
]

NOTES: dict[str, str] = {
    "t03": "b0 base thr03_flong stack",
    "t03_a5g10": "b0 trail gap 1%",
    "t03_a5g15": "b0 trail gap 1.5%（族劣参降权）",
    "t03_a7g15": "已迁C（A补充）；非B在册",
    "a7g15": "baug control = t03_a7g15",
    "a7g15_dsl2": "baug 当日第2次SL平仓 — 治8/23连环",
    "a7g15_dsl1": "baug 当日第1次SL即平剩余",
    "a7g15_cs2": "baug consec_sl cool+flat",
    "a7g15_thr05": "baug thr0.5% 少假开",
    "a7g15_avg": "baug majors_ref=avg",
    "a7g15_nfl": "baug 关隔夜平亏",
    "a7g15_dsl2_nfl": "baug dsl2+nfl",
    "a9g20": "baug trail arm9% gap2%",
    "a7g15_dsl2_thr05": "baug dsl2+thr05",
    "t03_nfl": "b0 关 slday+隔夜平亏",
    "t03_a5g10_nfl": "b0 a5g10 + nfl",
    "t03_avg": "b0 majors_ref=avg",
    "t03_notight": "b0 关 tight_block",
    "t02_a5g10": "b0 thr0.2% + a5g10",
    "t04_a5g10": "b0 thr0.4% + a5g10",
    "t03_a5g15_nfl_avg": "b0 组合放大",
    "ref_thr03_flong": "b1 对照 thr03",
    "split_t05": "b1 hedge_split",
    "flip_prior0": "b1 flip_long_up",
    "hedge_avg_t03": "b1 hedge_day_open avg thr03",
    "band_hs_s03": "b1 band hs soft03",
    "band_s03": "b1 band soft03",
    "hour_btc05": "b1 hour_btc_ret 0.5%",
    "hour_green_ll": "b1 hour green long losers",
    "hb_keep": "b1 hour_board_count_keep",
    "hour_btc0": "b1 hour_btc_ret 0%",
    "hb_count": "b1 hour_board_count",
    "thr03_flong": "jmar thr03+flong (A探针)",
    "thr03_flong_a5g10": "jmar thr03+a5g10",
    "thr03_flong_dsl2": "jmar thr03+dsl2",
    "thr03_flong_mfb10": "jmar thr03+mfb10",
    "thr03_flong_nfc": "jmar thr03 关 fc cool",
    "thr03_flong_nomf": "jmar thr03 关 major_flat",
    "thr03_only": "jmar 仅 thr03",
}


from _ledger_dd_util import (  # noqa: E402
    attach_dd,
    chain_compound,
    fmt_eq_dd,
    max_dd_from_daily,
    month_chunks,
)


def _rel(p: str | Path) -> str:
    pp = Path(p)
    try:
        return str(pp.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(pp).replace("\\", "/")


def _cell(eq: float, *srcs: str, dd: float | None = None) -> dict:
    out: dict = {"eq": float(eq), "src": [s for s in srcs if s]}
    if dd is not None:
        out["dd"] = float(dd)
    return out


SRC = {
    "b0": "runs/bt_flows/F_stratB_b0_s8_eq500_min100.json",
    "b0_log": "runs/bt_flows/F_stratB_b0_s8_eq500_min100.log",
    "b0_txt": "runs/bt_flows/F_stratB_b0_s8_eq500_min100.txt",
    "b1": "runs/bt_flows/F_stratB_b1_s8_eq500_min100.json",
    "b1_txt": "runs/bt_flows/F_stratB_b1_s8_eq500_min100.txt",
    "stars": "runs/bt_flows/F_stratB_stars_s8_eq500_min100.json",
    "stars_txt": "runs/bt_flows/F_stratB_stars_s8_eq500_min100.txt",
    "baug": "runs/bt_flows/F_stratB_baug_s8_eq500_min100.json",
    "baug_txt": "runs/bt_flows/F_stratB_baug_s8_eq500_min100.txt",
    "b2": "runs/bt_flows/F_stratB_b2_s8_eq500_min100.json",
    "b2_txt": "runs/bt_flows/F_stratB_b2_s8_eq500_min100.txt",
    "a7fill": "runs/bt_flows/F_stratB_a7fill_s8_eq500_min100.json",
    "a7fill_txt": "runs/bt_flows/F_stratB_a7fill_s8_eq500_min100.txt",
    "binv1": "runs/bt_flows/F_stratB_binv1_s8_eq500_min100.json",
    "binv1_txt": "runs/bt_flows/F_stratB_binv1_s8_eq500_min100.txt",
    "binv2": "runs/bt_flows/F_stratB_binv2_s8_eq500_min100.json",
    "binv2_txt": "runs/bt_flows/F_stratB_binv2_s8_eq500_min100.txt",
    "binv3": "runs/bt_flows/F_stratB_binv3_s8_eq500_min100.json",
    "binv3_txt": "runs/bt_flows/F_stratB_binv3_s8_eq500_min100.txt",
    "binv_state": "runs/bt_flows/F_stratB_binv_state_s8_eq500_min100.json",
    "binv_long": "runs/bt_flows/F_stratB_binv_long_s8_eq500_min100.json",
    "binv_mix": "runs/bt_flows/F_stratB_binv_mix_s8_eq500_min100.json",
    "jmar": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jmar_s8_eq500_min100.json",
    "jmar_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jmar_s8_eq500_min100.txt",
    "jdir": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jdir_s8_eq500_min100.json",
    "jdir_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jdir_s8_eq500_min100.txt",
}


def _ingest_json(path: Path, data: dict) -> None:
    if not path.exists():
        return
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw if isinstance(raw, list) else raw.get("results") or []
    src = _rel(path)
    for r in rows:
        if not isinstance(r, dict) or r.get("equity_end") is None:
            continue
        if r.get("error"):
            continue
        v = str(r.get("variant") or "")
        lab = str(r.get("label") or "")
        if not v or not lab:
            continue
        srcs = [src]
        dd = None
        daily = r.get("daily_path")
        if daily:
            srcs.append(_rel(daily))
            dd = max_dd_from_daily(daily)
        prev = (data.get(v) or {}).get(lab) or {}
        cell = _cell(float(r["equity_end"]), *srcs, dd=dd)
        if cell.get("dd") is None and prev.get("dd") is not None:
            cell["dd"] = prev["dd"]
        data.setdefault(v, {})[lab] = cell


def _ingest_b0_log(data: dict) -> None:
    """Partial fill while b0 still running."""
    log = FLOW / "F_stratB_b0_s8_eq500_min100.log"
    if not log.exists():
        return
    txt = log.read_text(encoding="utf-8", errors="replace")
    src = _rel(log)
    pat = re.compile(r"OK (\S+)/(\w+) eq=([0-9.]+)")
    for m in pat.finditer(txt):
        v, lab, eq = m.group(1), m.group(2), float(m.group(3))
        if lab in data.get(v, {}):
            continue
        data.setdefault(v, {})[lab] = _cell(eq, src)


def _gate_flags(eqs: dict[str, dict]) -> str:
    """Insurance gate labels per month (not old BE/full-cover hard doors)."""
    flags: list[str] = []
    for lab in MONTHS:
        e = eqs.get(lab, {}).get("eq")
        if e is None:
            continue
        e = float(e)
        mode = _a_mode(lab)
        short = lab[:3].upper()
        if mode == "a_loss" or lab in CRASH_MONTHS:
            if lab not in A_EQ:
                continue
            a = float(A_EQ[lab])
            strong = _strong_cut(lab)
            if strong is not None and e >= strong - 1e-9:
                flags.append(f"{short}_STRONG")
            elif e > a + 1e-9:
                flags.append(f"{short}_HELP")
            else:
                flags.append(f"{short}_SYNC")
        elif mode == "a_win":
            if e >= BE_CUT - 1e-9:
                flags.append(f"{short}_BE")
            elif e >= EQ0 - DRAG_SOFT - 1e-9:
                flags.append(f"{short}_FLAT")
            elif e >= EQ0 - DRAG_HARD - 1e-9:
                flags.append(f"{short}_DRAG")
            else:
                flags.append(f"{short}_COST")
        else:
            flags.append(f"{short}_—")
    return ",".join(flags) if flags else "—"


def _month_header(lab: str) -> str:
    return month_zh(lab)


def build() -> dict:
    data: dict[str, dict[str, dict]] = {}
    _ingest_json(ROOT / SRC["b1"], data)
    _ingest_json(ROOT / SRC["jmar"], data)
    _ingest_json(ROOT / SRC["jdir"], data)
    _ingest_json(ROOT / SRC["b0"], data)
    _ingest_json(ROOT / SRC["stars"], data)
    _ingest_json(ROOT / SRC["baug"], data)
    _ingest_json(ROOT / SRC["b2"], data)
    _ingest_json(ROOT / SRC["a7fill"], data)
    _ingest_json(ROOT / SRC["binv1"], data)
    _ingest_json(ROOT / SRC["binv2"], data)
    _ingest_json(ROOT / SRC["binv3"], data)
    _ingest_json(ROOT / SRC["binv_state"], data)
    _ingest_json(ROOT / SRC["binv_long"], data)
    _ingest_json(ROOT / SRC["binv_mix"], data)
    for p in sorted(FLOW.glob("F_stratB_binv_g*_s8_eq500_min100.json")):
        _ingest_json(p, data)
    _ingest_b0_log(data)

    if "t03" in data:
        ref = data.setdefault("ref_thr03_flong", {})
        for lab, cell in data["t03"].items():
            if lab not in ref:
                c = dict(cell)
                srcs = list(c.get("src") or [])
                srcs.append("alias:t03/b0")
                c["src"] = srcs
                ref[lab] = c

    auto_sync: list[str] = []
    for star in ACTIVE_B_STARS:
        if star in KICKED:
            continue
        eqs = data.get(star) or {}
        for lab in CRASH_MONTHS:
            if lab not in A_EQ:
                continue
            cell = eqs.get(lab)
            if not cell or cell.get("eq") is None:
                continue
            if float(cell["eq"]) <= float(A_EQ[lab]) + 1e-9:
                auto_sync.append(star)
                break
    kicked_set = set(KICKED) | set(auto_sync)
    active = [s for s in ACTIVE_B_STARS if s not in kicked_set]
    kicked = [s for s in ACTIVE_B_STARS if s in kicked_set] + [
        s for s in kicked_set if s not in ACTIVE_B_STARS
    ]
    KICKED_SHOW_MONTHS = ["feb26", "mar26", "apr26", "jun26", "aug26"]
    kicked_months: dict[str, dict[str, float]] = {}
    for s in kicked:
        eqs = data.get(s) or {}
        km: dict[str, float] = {}
        for m in KICKED_SHOW_MONTHS:
            if eqs.get(m) and eqs[m].get("eq") is not None:
                km[m] = float(eqs[m]["eq"])
        if km:
            kicked_months[s] = km
    kicked_jun = {s: km["jun26"] for s, km in kicked_months.items() if "jun26" in km}
    kicked_apr = {s: km["apr26"] for s, km in kicked_months.items() if "apr26" in km}
    kicked_why: dict[str, str] = {}
    sync_names = {
        "hb_count",
        "hour_btc0",
        "hb_keep",
        "hour_green_ll",
        "hour_btc05",
    }
    for s in kicked:
        why = []
        if s in auto_sync or s in sync_names:
            why.append("crash_SYNC")
        elif s.startswith("t03") or s.startswith("thr03") or s.startswith("ref_"):
            why.append("dedupe/降权")
        else:
            why.append("降权/劣参")
        if s in kicked_jun and "jun26" in A_EQ:
            j = kicked_jun[s]
            a = float(A_EQ["jun26"])
            if j <= a + 1e-9:
                if "crash_SYNC" not in why:
                    why.append(f"Jun{j:.0f}≤A{a:.0f}")
            else:
                why.append(f"Jun{j:.0f}>A(降权)")
        kicked_why[s] = ",".join(why) if why else "manual"

    matrix_rows = []
    for star in active:
        eqs = data.get(star, {})
        for m in list(eqs.keys()):
            eqs[m] = attach_dd(eqs[m], star, m)
        row = {
            "star": star,
            "note": NOTES.get(star, ""),
            "months": {},
            "gate": _gate_flags(eqs),
        }
        for m in MONTHS:
            row["months"][m] = eqs.get(m)
        matrix_rows.append(row)

    strong_cuts = {m: _strong_cut(m) for m in MONTHS}
    payload = {
        "eq0": EQ0,
        "goals": {
            "framing": "insurance",
            "crash_help": "B_eq > A_eq",
            "strong_cover_optional": True,
            "a_win_be_optional": BE_CUT,
            "drag_soft": DRAG_SOFT,
            "drag_hard": DRAG_HARD,
            "a_loss_jun_strong": round(JUN_STRONG, 1),
            "a_loss_aug_strong": round(AUG_STRONG, 1),
            "a_eq": A_EQ,
            "strong_cut": {
                k: (round(v, 1) if v is not None else None)
                for k, v in strong_cuts.items()
            },
        },
        "months": list(MONTHS),
        "active": active,
        "kicked": kicked,
        "kicked_jun26": kicked_jun,
        "kicked_apr26": kicked_apr,
        "kicked_months": kicked_months,
        "kicked_why": kicked_why,
        "auto_sync_kick": auto_sync,
        "matrix": matrix_rows,
        "evidence": data,
        "stack_note": (
            "B=真反向保险（对准A空头暴露/翻多失败；禁止thr03 A衍生）。"
            "崩月要 B>A（HELP）；平常月拖累软上限；COST过贵可弃。"
            "原 t03_a7g15 已迁 Strategy C（A补充）。"
            "踢：崩月SYNC + 去重/降权；不因Mar/Apr破保本硬踢。"
        ),
    }
    return payload


def render_md(payload: dict) -> str:
    months = payload["months"]
    a_line = " / ".join(
        f"{_month_header(m)}={A_EQ[m]:.0f}" for m in months if m in A_EQ
    )
    lines = [
        "# F Strategy B 明星台账（真反向保险）",
        "",
        "复利种子 500；与 A **同时跑**。`—` = 尚未测。格内：**末期权益(最大回撤%)**（有日线则补，不重测）。",
        "合计 = 各月末期相加；链式复利 = 500×Π(月末/500)，按列从左到右跳过空月。",
        "版式：先摘要（合计/链式复利），再按半年拆开月表，避免单表过宽。",
        "月列对齐 A 台账（`_rebuild_stars_ledger.MONTHS`）。",
        "",
        "**目标（真反向保险）**：对准 A 空头暴露 / 翻多失败；**禁止** thr03 A 衍生。"
        "崩月 `B>A`=HELP；平常月拖累软上限；COST 过贵可弃。"
        "原明星 `t03_a7g15` 已迁 **Strategy C（A补充）**。",
        f"**A 锚**：{a_line}",
        f"**拖累**：soft −{DRAG_SOFT:.0f}U（eq<{EQ0 - DRAG_SOFT:.0f}=DRAG）；"
        f"hard −{DRAG_HARD:.0f}U（eq<{EQ0 - DRAG_HARD:.0f}=COST）。",
        f"**STRONG 参考**：Jun≥{JUN_STRONG:.0f} / Aug≥{AUG_STRONG:.0f}（非硬门）。",
        "踢规则：崩月 SYNC（B≤A）或 `KICKED`（去重/降权）；**不因**平常月破保本踢。",
        f"**在册**：{', '.join(payload['active']) or '（空）'}",
        f"**已踢**：{', '.join(payload['kicked']) or '（无）'}",
        f"**栈备注**：{payload['stack_note']}",
        "",
        "## 摘要（合计 / 链式复利）",
        "",
        "| 明星 | 合计 | 链式复利 |",
        "|------|------:|------:|",
    ]
    rendered: list[tuple[str, dict, str, str]] = []
    for row in payload["matrix"]:
        s = 0.0
        n = 0
        chain_eqs: list[float] = []
        for m in months:
            c = row["months"].get(m)
            if c is None:
                continue
            s += float(c["eq"])
            n += 1
            chain_eqs.append(float(c["eq"]))
        sum_s = f"{s:.1f}" if n else "—"
        cc = chain_compound(chain_eqs, EQ0)
        chain_s = f"{cc:.1f}" if cc is not None else "—"
        rendered.append((row["star"], row["months"], sum_s, chain_s))
        lines.append(f"| {row['star']} | {sum_s} | {chain_s} |")

    for chunk in month_chunks(months, 6):
        zh0, zh1 = _month_header(chunk[0]), _month_header(chunk[-1])
        hdrs = [_month_header(m) for m in chunk]
        lines += [
            "",
            f"## 月表 {zh0}–{zh1}",
            "",
            "| 明星 | " + " | ".join(hdrs) + " |",
            "|------|" + "|".join(["------:"] * len(hdrs)) + "|",
        ]
        for star, mcells, _s, _c in rendered:
            cells = []
            for m in chunk:
                c = mcells.get(m)
                if c is None:
                    cells.append("—")
                else:
                    cells.append(fmt_eq_dd(float(c["eq"]), c.get("dd")))
            lines.append(f"| {star} | " + " | ".join(cells) + " |")

    lines += ["", "## 过门判定（表外）", ""]
    for row in payload["matrix"]:
        g = row.get("gate") or "—"
        lines.append(f"- `{row['star']}`：{g}")

    lines += ["", "## 备注（表外）", ""]
    for row in payload["matrix"]:
        note = (row.get("note") or "—").replace("|", "/")
        lines.append(f"- `{row['star']}`：{note}")

    lines += [
        "",
        "## 证据索引（有数格）",
        "",
        "| 明星 | 月 | 权益 | 来源 |",
        "|------|----|---:|------|",
    ]
    for row in payload["matrix"]:
        for m in months:
            c = row["months"].get(m)
            if not c:
                continue
            srcs = "<br>".join(f"`{s}`" for s in c.get("src") or [])
            lines.append(
                f"| {row['star']} | {month_zh(m)} | {c['eq']:.1f} | {srcs} |"
            )

    kicked_months = payload.get("kicked_months") or {}
    kicked_why = payload.get("kicked_why") or {}
    if payload.get("kicked"):
        show_m = ["feb26", "mar26", "apr26", "jun26", "aug26"]
        hdr = " | ".join(month_zh(m) for m in show_m)
        sep = "|".join(["------:"] * len(show_m))
        lines += [
            "",
            "## 已踢（崩月 SYNC / 去重降权）",
            "",
            f"| 明星 | {hdr} | 原因 | 备注 |",
            f"|------|{sep}|------|------|",
        ]
        for s in payload["kicked"]:
            km = kicked_months.get(s) or {}
            cells = []
            for m in show_m:
                v = km.get(m)
                cells.append(f"{v:.1f}" if v is not None else "—")
            why = kicked_why.get(s) or "—"
            note = (NOTES.get(s) or "—").replace("|", "/")
            lines.append(f"| {s} | {' | '.join(cells)} | {why} | {note} |")

    lines += [
        "",
        "## 重建",
        "",
        "```",
        "python scripts/_rebuild_b_stars_ledger.py",
        "```",
        "",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    payload = build()
    LEDGER_JSON.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    LEDGER_MD.write_text(render_md(payload), encoding="utf-8")
    n_cells = sum(
        1
        for r in payload["matrix"]
        for m in payload["months"]
        if r["months"].get(m)
    )
    print(
        f"Wrote {_rel(LEDGER_MD)} + {_rel(LEDGER_JSON)} "
        f"active={len(payload['active'])} cells={n_cells} kicked={len(payload['kicked'])}"
    )


if __name__ == "__main__":
    main()
