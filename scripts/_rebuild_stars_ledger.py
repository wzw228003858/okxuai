#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild F_STARS_LEDGER from known runs + optional new results.

Living table of active stars × (base|fc2|fc3|fc4) × months.
Each cell keeps eq + source file (evidence). Kick = remove from ACTIVE_STARS.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
LEDGER_JSON = FLOW / "F_STARS_LEDGER.json"
LEDGER_MD = FLOW / "F_STARS_LEDGER.md"

# paths relative to repo root for stable evidence refs
def _rel(p: str | Path) -> str:
    pp = Path(p)
    try:
        return str(pp.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(pp).replace("\\", "/")


ACTIVE_STARS = [
    # 2026-09-22：只留 cs2；踢 dsl2_mfb10 / mfb10
    "a5g05_cs2_mfb10",  # 基线；主格只留基线1s
]

# 备用星：2026-09-25 踢出 — livebug_short 与基线比特级一致（force_entry_short 在 long≈0 路径空操作）
BACKUP_STARS: list[str] = []

# Living cools: A 只留 ugl_dom 基线。打板（bj01）已拆到 F_D_STARS_LEDGER。
# 2026-10-01 踢 bj01_* 出 A 台账（迁 D）；此前踢旁轨 / 旧1m/1s/1H。
MAJORS_BAR_COOLS = ["ugl_dom"]
KICKED_MAJORS_BAR_COOLS = [
    "1m",
    "1s",
    "ugs",
    "ugl",
    "ull",
    "uls",
    "bj01_rev",
    "bj01_mm03",
    "bj01_ps60",
    "bj01_ps60_h1div",
]

# 在册待测：空
PENDING_QUEUE: list[dict] = []

# 2026-10-12：A 台账只留 25年10月–26年9月。更早月份留在种子里，不进表。
MONTHS = [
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

# 表头中文（键仍用 sep25 等内部标签）
MONTH_ZH: dict[str, str] = {
    "jan24": "24年1月",
    "feb24": "24年2月",
    "mar24": "24年3月",
    "apr24": "24年4月",
    "may24": "24年5月",
    "jun24": "24年6月",
    "jul24": "24年7月",
    "aug24": "24年8月",
    "sep24": "24年9月",
    "oct24": "24年10月",
    "nov24": "24年11月",
    "dec24": "24年12月",
    "jan25": "25年1月",
    "feb25": "25年2月",
    "mar25": "25年3月",
    "apr25": "25年4月",
    "may25": "25年5月",
    "jun25": "25年6月",
    "jul25": "25年7月",
    "aug25": "25年8月",
    "sep25": "25年9月",
    "oct25": "25年10月",
    "nov25": "25年11月",
    "dec25": "25年12月",
    "jan26": "26年1月",
    "feb26": "26年2月",
    "mar26": "26年3月",
    "apr26": "26年4月",
    "may26": "26年5月",
    "jun26": "26年6月",
    "jul26": "26年7月",
    "aug26": "26年8月",
    "sep26": "26年9月",
}


def month_zh(lab: str) -> str:
    return MONTH_ZH.get(lab, lab)


def _strip_dropped_months(tree: dict) -> None:
    """Drop 24年1月/2月 from a ledger tree (star→cool→month or star→month)."""
    if not isinstance(tree, dict):
        return
    tree.pop("jan24", None)
    tree.pop("feb24", None)
    for node in tree.values():
        if not isinstance(node, dict):
            continue
        node.pop("jan24", None)
        node.pop("feb24", None)
        for child in node.values():
            if isinstance(child, dict):
                child.pop("jan24", None)
                child.pop("feb24", None)


COOLS = ["", "fc2", "fc3", "fc4"]

KICKED: list[str] = [
    "t10mb",
    "t10",
    "t10_mreg",
    # 2026-09-20：Jan26<400 整星出局（旧 rcfe* 栈）
    "rcfe",
    "rcfe_dx12",
    "rcf",
    "rcfe_both",
    "rcfe_dxon",
    # 2026-09-21：Mar26 无 mfb 全员~320 → 踢星
    "a5g05_dsl2",
    "a5g08_dsl2",
    "a5g10_dsl2",
    "a5g05_cs2",
    "a5g08_cs2",
    "a5g10_cs2",
    # 2026-09-22：踢 h1_1pct（Feb 腰斩 / Jun 不够 / jh1 已弃）
    "h1_1pct",
    # 2026-09-22：dsl2 族只留 a5g05（优于 a8/a10）
    "a5g08_dsl2_mfb10",
    "a5g10_dsl2_mfb10",
    # 2026-09-22：cs2/mfb10 劣参
    "a5g10_cs2_mfb10",
    "a5g08_mfb10",
    # 2026-09-22：参考星也踢（用户决定）
    "a5g05_mfb20_flong_nfl",
    # 2026-09-22：用户踢 — 在册只留 a5g05_cs2_mfb10
    "a5g05_dsl2_mfb10",
    "a5g05_mfb10",
]

# star_cool tags kicked by Dec|Jan|Mar gate.
KICKED_VARIANTS: list[str] = [
    "rcfe",
    "rcf",
    "rcf_fc2",
    "rcf_fc3",
    "rcfe_both",
    "rcfe_both_fc2",
    "rcfe_both_fc3",
    "rcfe_dxon",
    "rcfe_dxon_fc2",
    "rcfe_dxon_fc3",
    "rcfe_dxon_fc4",
    # Jan26<400（曾过 Dec 门的活页）
    "rcfe_fc2",
    "rcfe_fc3",
    "rcfe_fc4",
    "rcfe_dx12",
    "rcfe_dx12_fc2",
    "rcfe_dx12_fc3",
    "rcfe_dx12_fc4",
    "rcf_fc4",
    "rcfe_both_fc4",
    # Mar26 无 mfb
    "a5g05_dsl2",
    "a5g08_dsl2",
    "a5g10_dsl2",
    "a5g05_cs2",
    "a5g08_cs2",
    "a5g10_cs2",
]

DEC_CUT = 400.0
JAN_CUT = 400.0
MAR_CUT = 400.0

# Evidence sources (repo-relative). Prefer .json / .txt run artifacts.
SRC = {
    # base stars — per-month OOS packs
    "stars_sep": "runs/bt_flows/F_STRATEGY_LEARNINGS.md#Dec25五星OOS",
    "stars5_dec": "runs/bt_flows/F_flip05_sl10_stars5_s8_dec25_eq500_min100.json",
    "stars7_nov": "runs/bt_flows/F_flip05_sl10_stars7_s8_nov25_eq500_min100.json",
    "stars8_oct": "runs/bt_flows/F_flip05_sl10_stars8_s8_oct25_eq500_min100.json",
    "learnings": "runs/bt_flows/F_STRATEGY_LEARNINGS.md",
    "fcool": "runs/bt_flows/F_flip05_sl10_rcfe_fcool_s8_4w_eq500_min100.json",
    "fc3": "runs/bt_flows/F_flip05_sl10_rcfe_fc3_s8_4w_eq500_min100.json",
    "stars5_fc2": "runs/bt_flows/F_flip05_sl10_stars5_fc2_s8_4w_eq500_min100.json",
    "jan26": "runs/bt_flows/F_flip05_sl10_stars5_fc234_s8_jan26_eq500_min100.json",
    "dec_miss": "runs/bt_flows/F_flip05_sl10_stars_dec_miss_s8_eq500_min100.json",
    "living_son": "runs/bt_flows/F_flip05_sl10_stars_living_son_s8_eq500_min100.json",
    "fcool_txt": "runs/bt_flows/F_flip05_sl10_rcfe_fcool_s8_4w_eq500_min100.txt",
    "fc3_txt": "runs/bt_flows/F_flip05_sl10_rcfe_fc3_s8_4w_eq500_min100.txt",
    "stars5_fc2_txt": "runs/bt_flows/F_flip05_sl10_stars5_fc2_s8_4w_eq500_min100.txt",
    "dec_miss_txt": "runs/bt_flows/F_flip05_sl10_stars_dec_miss_s8_eq500_min100.txt",
    "living_son_txt": "runs/bt_flows/F_flip05_sl10_stars_living_son_s8_eq500_min100.txt",
    "kicked_variants": "runs/bt_flows/F_STARS_KICKED_VARIANTS.json",
    "ovn_r4": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r4_s8_eq500_min100.json",
    "ovn_r4_txt": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r4_s8_eq500_min100.txt",
    "ovn_r3": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r3_s8_eq500_min100.json",
    "ovn_r3_txt": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r3_s8_eq500_min100.txt",
    "ovn_r2": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r2_s8_eq500_min100.json",
    "ovn_r2_txt": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r2_s8_eq500_min100.txt",
    "ovn_r5b": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r5b_s8_eq500_min100.json",
    "ovn_r5b_txt": "runs/bt_flows/F_flip05_sl10_jan26_ovn_r5b_s8_eq500_min100.txt",
    "ovn_pending": "runs/bt_flows/F_flip05_sl10_jan26_ovn_pending_s8_eq500_min100.json",
    "ovn_pending_txt": "runs/bt_flows/F_flip05_sl10_jan26_ovn_pending_s8_eq500_min100.txt",
    "stars_feb26": "runs/bt_flows/F_flip05_sl10_stars_feb26_s8_eq500_min100.json",
    "stars_feb26_txt": "runs/bt_flows/F_flip05_sl10_stars_feb26_s8_eq500_min100.txt",
    "stars_mar26": "runs/bt_flows/F_flip05_sl10_stars_mar26_s8_eq500_min100.json",
    "stars_mar26_txt": "runs/bt_flows/F_flip05_sl10_stars_mar26_s8_eq500_min100.txt",
    "stars_apr26": "runs/bt_flows/F_flip05_sl10_stars_apr26_s8_eq500_min100.json",
    "stars_apr26_txt": "runs/bt_flows/F_flip05_sl10_stars_apr26_s8_eq500_min100.txt",
    "stars_jun26": "runs/bt_flows/F_flip05_sl10_stars_jun26_s8_eq500_min100.json",
    "stars_jun26_txt": "runs/bt_flows/F_flip05_sl10_stars_jun26_s8_eq500_min100.txt",
    "stars_jul26": "runs/bt_flows/F_flip05_sl10_stars_jul26_s8_eq500_min100.json",
    "stars_jul26_txt": "runs/bt_flows/F_flip05_sl10_stars_jul26_s8_eq500_min100.txt",
    "stars_aug26": "runs/bt_flows/F_flip05_sl10_stars_aug26_s8_eq500_min100.json",
    "stars_aug26_txt": "runs/bt_flows/F_flip05_sl10_stars_aug26_s8_eq500_min100.txt",
    "stars_aug25": "runs/bt_flows/F_flip05_sl10_stars_aug25_s8_eq500_min100.json",
    "stars_aug25_txt": "runs/bt_flows/F_flip05_sl10_stars_aug25_s8_eq500_min100.txt",
    "stars_jul25": "runs/bt_flows/F_flip05_sl10_stars_jul25_s8_eq500_min100.json",
    "stars_jul25_txt": "runs/bt_flows/F_flip05_sl10_stars_jul25_s8_eq500_min100.txt",
    "stars_jun25": "runs/bt_flows/F_flip05_sl10_stars_jun25_s8_eq500_min100.json",
    "stars_jun25_txt": "runs/bt_flows/F_flip05_sl10_stars_jun25_s8_eq500_min100.txt",
    "stars_may25": "runs/bt_flows/F_flip05_sl10_stars_may25_s8_eq500_min100.json",
    "stars_may25_txt": "runs/bt_flows/F_flip05_sl10_stars_may25_s8_eq500_min100.txt",
    "stars_apr25": "runs/bt_flows/F_flip05_sl10_stars_apr25_s8_eq500_min100.json",
    "stars_apr25_txt": "runs/bt_flows/F_flip05_sl10_stars_apr25_s8_eq500_min100.txt",
    "stars_mar25": "runs/bt_flows/F_flip05_sl10_stars_mar25_s8_eq500_min100.json",
    "stars_mar25_txt": "runs/bt_flows/F_flip05_sl10_stars_mar25_s8_eq500_min100.txt",
    "stars_feb25": "runs/bt_flows/F_flip05_sl10_stars_feb25_s8_eq500_min100.json",
    "stars_feb25_txt": "runs/bt_flows/F_flip05_sl10_stars_feb25_s8_eq500_min100.txt",
    "stars_jan25": "runs/bt_flows/F_flip05_sl10_stars_jan25_s8_eq500_min100.json",
    "stars_jan25_txt": "runs/bt_flows/F_flip05_sl10_stars_jan25_s8_eq500_min100.txt",
    "livebug_may24": "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.json",
    "livebug_may24_txt": "runs/bt_flows/F_flip05_sl10_live_bug_short_may24_s8_eq500_min100.txt",
    "livebug_jan25_afix": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.json",
    "livebug_jan25_afix_txt": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_Afix_s8_eq500_min100.txt",
    "livebug_jan25": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.json",
    "livebug_jan25_txt": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.txt",
    "ac24fill": "runs/bt_flows/F_flip05_sl10_ac24fill_s8_eq500_min200.json",
    "stars_may26fill": "runs/bt_flows/F_flip05_sl10_may26fill_s8_eq500_min200.json",
    "ovn_jh1": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jh1_s8_eq500_min100.json",
    "ovn_jh1_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jh1_s8_eq500_min100.txt",
    "ovn_j2": "runs/bt_flows/F_flip05_sl10_jun26_ovn_j2_s8_eq500_min100.json",
    "ovn_j2_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_j2_s8_eq500_min100.txt",
}


from _ledger_dd_util import (  # noqa: E402
    attach_dd,
    chain_compound,
    fmt_eq_dd,
    max_dd_from_daily,
    month_chunks,
)


def _cell(eq: float, *srcs: str, dd: float | None = None) -> dict:
    out: dict = {"eq": float(eq), "src": [s for s in srcs if s]}
    if dd is not None:
        out["dd"] = float(dd)
    return out


# Hand-curated seed with evidence. Shape: star -> cool -> month -> {eq, src[]}
# 2026-09-20：凡 Jan26>400 进星。a5g05_dsl2 主格用 r5b loss-only（Jan/Sep/Nov）；
# Oct/Dec 仍为 r3（旧全平 dsl），跨口径勿混读 sum。
SEED: dict[str, dict[str, dict[str, dict]]] = {
    "a5g05_dsl2_mfb10": {
        "": {
            "sep25": _cell(946.0, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "oct25": _cell(5644.1, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "nov25": _cell(464.8, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "dec25": _cell(640.6, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "jan26": _cell(467.9, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
        },
    },
    "a5g05_dsl2": {
        "": {
            "sep25": _cell(962.7, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "oct25": _cell(3691.3, SRC["ovn_r3"], SRC["ovn_r3_txt"]),  # r3 全平
            "nov25": _cell(552.0, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "dec25": _cell(657.5, SRC["ovn_r3"], SRC["ovn_r3_txt"]),  # r3 全平
            "jan26": _cell(483.9, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
        },
    },
    "a5g08_dsl2": {
        "": {
            "sep25": _cell(956.0, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "oct25": _cell(3639.0, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "nov25": _cell(566.9, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "dec25": _cell(642.5, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "jan26": _cell(457.5, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
        },
    },
    "a5g10_dsl2": {
        "": {
            "sep25": _cell(951.6, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "oct25": _cell(3597.1, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "nov25": _cell(560.2, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "dec25": _cell(639.8, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "jan26": _cell(454.1, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
        },
    },
    "a5g10_dsl2_mfb10": {
        "": {
            "sep25": _cell(916.9, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "oct25": _cell(5308.2, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "nov25": _cell(451.5, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "dec25": _cell(623.4, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
            "jan26": _cell(452.4, SRC["ovn_r3"], SRC["ovn_r3_txt"]),
        },
    },
    "a5g05_cs2": {
        "": {
            "sep25": _cell(910.5, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "oct25": _cell(3787.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(870.6, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "dec25": _cell(662.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(435.2, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
        },
    },
    "a5g05_cs2_mfb10": {
        "": {
            "sep25": _cell(909.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(5663.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(715.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(633.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(456.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
        },
    },
    # 备用：错误实盘 force_entry_short（不进 ACTIVE_STARS）
    "a5g05_cs2_mfb10_livebug_short": {
        "": {
            "may24": _cell(
                207.2,
                SRC["livebug_may24"],
                SRC["livebug_may24_txt"],
                dd=67.0,
            ),
            "jan25": _cell(
                1470.1,
                SRC["livebug_jan25_afix"],
                SRC["livebug_jan25_afix_txt"],
                dd=36.3,
            ),
        },
    },
    "h1_1pct": {
        "": {
            "sep25": _cell(909.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(5663.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(715.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(633.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(456.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "feb26": _cell(965.6, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "mar26": _cell(548.65, SRC["ovn_jh1"], SRC["ovn_jh1_txt"]),
            "apr26": _cell(545.59, SRC["ovn_jh1"], SRC["ovn_jh1_txt"]),
            "jun26": _cell(207.49, SRC["ovn_jh1"], SRC["ovn_jh1_txt"]),
        },
    },
    "a5g05_mfb20_flong_nfl": {
        "": {
            "sep25": _cell(621.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(3575.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(1563.6, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(552.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(558.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "feb26": _cell(2822.0, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "mar26": _cell(594.32, SRC["ovn_j2"], SRC["ovn_j2_txt"]),
            "apr26": _cell(594.01, SRC["ovn_j2"], SRC["ovn_j2_txt"]),
            "jun26": _cell(171.52, SRC["ovn_j2"], SRC["ovn_j2_txt"]),
        },
    },
    "a5g08_dsl2_mfb10": {
        "": {
            "sep25": _cell(946.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(5477.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(460.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(622.8, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(441.4, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
        },
    },
    "a5g10_cs2_mfb10": {
        "": {
            "sep25": _cell(878.0, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(5326.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(694.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(616.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(440.3, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
        },
    },
    "a5g08_cs2": {
        "": {
            "sep25": _cell(904.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(3733.8, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(862.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(647.4, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(429.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
        },
    },
    "a5g08_mfb10": {
        "": {
            "sep25": _cell(903.9, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "oct25": _cell(4830.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(640.3, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(592.1, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(401.2, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
        },
    },
    "a5g05_mfb10": {
        "": {
            "sep25": _cell(918.6, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "oct25": _cell(4994.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(649.5, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
            "dec25": _cell(601.5, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(409.4, SRC["ovn_r5b"], SRC["ovn_r5b_txt"]),
        },
    },
    "a5g10_cs2": {
        "": {
            "sep25": _cell(900.1, SRC["ovn_r2"], SRC["ovn_r2_txt"]),
            "oct25": _cell(3690.8, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "nov25": _cell(853.3, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "dec25": _cell(644.7, SRC["ovn_pending"], SRC["ovn_pending_txt"]),
            "jan26": _cell(408.4, SRC["ovn_r2"], SRC["ovn_r2_txt"]),
        },
    },
}


def _tag(star: str, cool: str) -> str:
    return star if not cool else f"{star}_{cool}"


def _cool_label(cool: str) -> str:
    """Display label for cool/variant column (majors day_open bar split)."""
    if cool in ("", "1H"):
        return "已踢1H"  # 主流仅 1H — 已踢出主基线
    if cool == "1m":
        return "已踢基线1m"  # 达标涨后不开（thr_no_entry）— 2026-09-29 踢
    if cool == "1s":
        return "已踢1s"  # 现价曾用 1s — 已降主基线为 1m
    if cool == "ugs":
        return "ugs涨空"  # 日开涨达标→冻涨幅榜开空
    if cool == "ugl":
        return "ugl涨多"  # 日开涨达标→冻涨幅榜开多
    if cool == "ull":
        return "ull跌多"  # 日开涨达标→冻跌幅榜开多
    if cool == "uls":
        return "uls跌空"  # 日开涨达标→冻跌幅榜开空
    if cool == "ugl_dom":
        return "基线"  # 涨强多升为基线：日开涨达标且冻涨可开明显强于冻跌→开多
    if cool == "bj01_rev":
        return "bj01开板"  # BJ 0/1点半仓×3；无冻榜；涨幅榜多/跌幅榜空
    if cool == "bj01_ps60":
        return "bj01峰停60"  # head1+1m；峰值停≥60m且peak<1%且仍红→平
    if cool == "bj01_ps60_h1div":
        return "打板基线"  # 原 bj01峰停60+禁H1div：head1+1m+ps60+H0多div禁H1
    if cool == "bj01_mm03":
        return "bj01劣优0.3"  # head1+1m；peak/mae<0.3且持≥60m且仍红→平（次优）
    return cool or "基线"


def _normalize_cell(v) -> dict | None:
    if v is None:
        return None
    if isinstance(v, dict) and "eq" in v:
        out: dict = {"eq": float(v["eq"]), "src": list(v.get("src") or [])}
        if v.get("dd") is not None:
            out["dd"] = float(v["dd"])
        if v.get("eq_legacy") is not None:
            out["eq_legacy"] = float(v["eq_legacy"])
        if v.get("dd_legacy") is not None:
            out["dd_legacy"] = float(v["dd_legacy"])
        if v.get("eq_retest") is not None:
            out["eq_retest"] = float(v["eq_retest"])
        if v.get("dd_retest") is not None:
            out["dd_retest"] = float(v["dd_retest"])
        if v.get("src_retest"):
            out["src_retest"] = list(v.get("src_retest") or [])
        return out
    return {"eq": float(v), "src": []}


def merge_cell(data: dict, star: str, cool: str, month: str, cell: dict) -> None:
    prev = (data.get(star) or {}).get(cool, {}).get(month) or {}
    new: dict = {
        "eq": float(cell["eq"]),
        "src": list(cell.get("src") or []),
    }
    if cell.get("dd") is not None:
        new["dd"] = float(cell["dd"])
    elif prev.get("dd") is not None:
        new["dd"] = float(prev["dd"])
    # Legacy sidefix slash (disabled overlay; preserve if present)
    if cell.get("eq_legacy") is not None:
        new["eq_legacy"] = float(cell["eq_legacy"])
    elif prev.get("eq_legacy") is not None:
        new["eq_legacy"] = float(prev["eq_legacy"])
    if cell.get("dd_legacy") is not None:
        new["dd_legacy"] = float(cell["dd_legacy"])
    elif prev.get("dd_legacy") is not None:
        new["dd_legacy"] = float(prev["dd_legacy"])
    # Oldpath retest slash: keep eq (old); overwrite eq_retest when provided
    if cell.get("eq_retest") is not None:
        new["eq_retest"] = float(cell["eq_retest"])
    elif prev.get("eq_retest") is not None:
        new["eq_retest"] = float(prev["eq_retest"])
    if cell.get("dd_retest") is not None:
        new["dd_retest"] = float(cell["dd_retest"])
    elif prev.get("dd_retest") is not None:
        new["dd_retest"] = float(prev["dd_retest"])
    if cell.get("src_retest"):
        new["src_retest"] = list(cell.get("src_retest") or [])
    elif prev.get("src_retest"):
        new["src_retest"] = list(prev.get("src_retest") or [])
    data.setdefault(star, {}).setdefault(cool, {})[month] = new


def load_kicked_variants() -> list[str]:
    p = ROOT / SRC["kicked_variants"]
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            kv = raw.get("kicked_variants")
            if isinstance(kv, list) and kv:
                return [str(x) for x in kv]
        except Exception:
            pass
    return list(KICKED_VARIANTS)


def load_json_results() -> dict:
    """Overlay from finished run JSONs (overrides seed eq + sets src to that json)."""
    extra: dict = {}
    patterns = [
        SRC["stars5_fc2"],
        SRC["fcool"],
        SRC["fc3"],
        SRC["jan26"],
        SRC["stars5_dec"],
        SRC["stars7_nov"],
        SRC["stars8_oct"],
        SRC["dec_miss"],
        SRC["living_son"],  # last wins for Sep/Oct/Nov living fill
        SRC["ovn_r2"],
        SRC["ovn_r3"],
        SRC["ovn_r4"],
        SRC["ovn_r5b"],  # last wins: loss-only dsl2 Jan/Sep/Nov + cs2
        SRC["ovn_pending"],  # pending fill + new Jan>400 stars
        SRC["stars_feb26"],
        SRC["stars_mar26"],
        SRC["stars_apr26"],
        SRC["stars_jun26"],
        SRC["stars_jul26"],
        SRC["stars_aug26"],
        SRC["stars_aug25"],
        SRC["stars_jul25"],
        SRC["stars_jun25"],
        SRC["stars_may25"],
        SRC["stars_apr25"],
        SRC["stars_mar25"],
        SRC["stars_feb25"],
        SRC["stars_jan25"],
        SRC["ac24fill"],
        SRC["stars_may26fill"],
        SRC["ovn_jh1"],  # h1_1pct Mar/Apr/Jun
        SRC["ovn_j2"],  # a5g05_mfb20_flong_nfl Mar/Apr/Jun
    ]
    kicked_v = set(load_kicked_variants())
    for rel in patterns:
        p = ROOT / rel
        if not p.exists():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else raw.get("results") or []
        src = _rel(p)
        for r in rows:
            if not isinstance(r, dict) or r.get("equity_end") is None:
                continue
            v = str(r.get("variant") or "")
            lab = str(r.get("label") or "")
            if not v or not lab:
                continue
            cool = ""
            star = v
            for c in ("fc4", "fc3", "fc2"):
                if v.endswith(f"_{c}"):
                    cool = c
                    star = v[: -len(c) - 1]
                    break
            if star in KICKED:
                continue
            if _tag(star, cool) in kicked_v:
                # still record for kicked section via seed/data; skip living overlay? keep data
                pass
            daily = r.get("daily_path")
            srcs = [src]
            dd = None
            if daily:
                srcs.append(_rel(daily))
                dd = max_dd_from_daily(daily)
            txt = p.with_suffix(".txt")
            if txt.exists():
                srcs.append(_rel(txt))
            merge_cell(
                extra, star, cool, lab, _cell(float(r["equity_end"]), *srcs, dd=dd)
            )
    return extra


def _backfill_dd_tree(tree: dict) -> None:
    """Fill missing dd on star→cool→month cells from daily CSVs."""
    for star, cools in tree.items():
        for cool, months in cools.items():
            tag = _tag(star, cool)
            for m, cell in list(months.items()):
                if not isinstance(cell, dict):
                    continue
                months[m] = attach_dd(cell, tag, m)


def _load_livebug_a_sidecar() -> dict:
    """Merge fill ingest sidecar into livebug backup SEED cool→months."""
    p = FLOW / "F_BACKUP_LIVEBUG_A_SEED.json"
    base = dict((SEED.get("a5g05_cs2_mfb10_livebug_short") or {}).get("") or {})
    if not p.exists():
        return {"": base}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"": base}
    months = ((raw.get("a5g05_cs2_mfb10_livebug_short") or {}).get("") or {})
    merged = dict(base)
    for m, cell in months.items():
        if isinstance(cell, dict) and cell.get("eq") is not None:
            merged[m] = cell
    return {"": merged}


def _apply_sidefix_baseline_a(data: dict) -> None:
    """DISABLED 2026-09-25: sidefix unlock (write side=long) rejected.

    User: pre-sidefix ledger (long≈0 / mar24≈4015) is authoritative; live follows
    old BT wiring. Do not overlay F_SIDEFIX_BASELINE_A_SEED.json.
    """
    return


def _wipe_ac_months() -> bool:
    """F_WIPE_AC_MONTHS present → blank active month eqs; sidecars are sole source."""
    return (FLOW / "F_WIPE_AC_MONTHS").exists()


def _load_or_build_legacy_ref_a() -> dict:
    """Wipe 前旧月末权益（基线1H 老路径 SEED+历史包），冻结到 sidecar 供台账末尾参考。"""
    snap = FLOW / "F_LEGACY_REF_A_SEED.json"
    if snap.exists():
        try:
            raw = json.loads(snap.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw:
                _strip_dropped_months(raw)
                return raw
        except Exception:
            pass
    data: dict = {}
    for star in ACTIVE_STARS:
        for cool, months in (SEED.get(star) or {}).items():
            if cool == "1m":
                continue
            for m, cell in months.items():
                merge_cell(data, star, cool, m, _normalize_cell(cell) or _cell(0.0))
    for star, cools in load_json_results().items():
        if star not in ACTIVE_STARS:
            continue
        for cool, months in cools.items():
            if cool == "1m":
                continue
            for m, cell in months.items():
                merge_cell(data, star, cool, m, cell)
    _backfill_dd_tree(data)
    out: dict = {}
    for star, cools in data.items():
        out[star] = {}
        for cool, months in cools.items():
            row: dict = {}
            for m, cell in months.items():
                if m not in MONTHS:
                    continue
                c = _normalize_cell(cell)
                if not c:
                    continue
                row[m] = {
                    "eq": float(c["eq"]),
                    "src": list(c.get("src") or []),
                    **({"dd": float(c["dd"])} if c.get("dd") is not None else {}),
                }
            if row:
                out[star][cool] = row
    snap.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def _apply_oldpath_retest_a(data: dict) -> None:
    """F_OLDPATH_RETEST_A_SEED = 基线1H. 2026-09-25 已踢出主格 — 不写 living。"""
    return


def _load_kicked_baseline_1h_a() -> dict:
    """wipe 后测过的基线1H（cool ""）→ 附录参考，不参与合计。"""
    p = FLOW / "F_OLDPATH_RETEST_A_SEED.json"
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict = {}
    for star, cools in (raw or {}).items():
        if star not in ACTIVE_STARS or not isinstance(cools, dict):
            continue
        months: dict = {}
        # shape: {star: {"": {month: cell}}} or {star: {month: cell}}
        nested = cools.get("") if isinstance(cools.get(""), dict) else None
        src_months = nested if nested is not None else cools
        for m, cell in (src_months or {}).items():
            if m == "1m" or m not in MONTHS:
                continue
            if not isinstance(cell, dict) or cell.get("eq") is None:
                continue
            months[m] = {
                "eq": float(cell["eq"]),
                "src": list(cell.get("src") or []),
                **({"dd": float(cell["dd"])} if cell.get("dd") is not None else {}),
            }
        if months:
            out.setdefault(star, {})[""] = months
    return out


def _load_kicked_baseline_1s_a() -> dict:
    """原 1S sidecar 已 promote 为基线1m（同轨）→ 不再单独附录重复数。"""
    return {}


def _apply_oldpath_1m_a(data: dict) -> None:
    """Fill/overwrite cool=1m from F_OLDPATH_1M_A_SEED.json（现网主基线）。

    Shape: {star: {"1m": {month: cell}}} or {star: {month: ...}} → cool 1m.
    """
    p = FLOW / "F_OLDPATH_1M_A_SEED.json"
    if not p.exists():
        return
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return
    for star, blob in (raw or {}).items():
        if star not in ACTIVE_STARS:
            continue
        if not isinstance(blob, dict):
            continue
        if "1m" in blob and isinstance(blob["1m"], dict):
            months = blob["1m"]
        elif "1s" in blob and isinstance(blob["1s"], dict):
            # compat: mislabeled
            months = blob["1s"]
        elif any(k in MONTHS for k in blob):
            months = blob
        else:
            months = (blob.get("") or {}) if isinstance(blob.get(""), dict) else {}
        for m, cell in months.items():
            if m not in MONTHS:
                continue
            if not isinstance(cell, dict) or cell.get("eq") is None:
                continue
            merge_cell(data, star, "1m", m, _normalize_cell(cell) or _cell(float(cell["eq"])))


def _apply_oldpath_ugs_a(data: dict) -> None:
    """Fill cool=ugs from F_OLDPATH_UGS_A_SEED.json（日开涨→冻涨幅榜开空）。"""
    _apply_oldpath_bar_cool_a(data, cool="ugs", path=FLOW / "F_OLDPATH_UGS_A_SEED.json")


def _apply_oldpath_ugl_a(data: dict) -> None:
    """Fill cool=ugl from F_OLDPATH_UGL_A_SEED.json（日开涨→冻涨幅榜开多）。"""
    _apply_oldpath_bar_cool_a(data, cool="ugl", path=FLOW / "F_OLDPATH_UGL_A_SEED.json")


def _apply_oldpath_ull_a(data: dict) -> None:
    """Fill cool=ull from F_OLDPATH_ULL_A_SEED.json（日开涨→冻跌幅榜开多）。"""
    _apply_oldpath_bar_cool_a(data, cool="ull", path=FLOW / "F_OLDPATH_ULL_A_SEED.json")


def _apply_oldpath_uls_a(data: dict) -> None:
    """Fill cool=uls from F_OLDPATH_ULS_A_SEED.json（日开涨→冻跌幅榜开空）。"""
    _apply_oldpath_bar_cool_a(data, cool="uls", path=FLOW / "F_OLDPATH_ULS_A_SEED.json")


def _apply_oldpath_ugl_dom_a(data: dict) -> None:
    """Fill cool=ugl_dom from F_OLDPATH_UGL_DOM_A_SEED.json。"""
    _apply_oldpath_bar_cool_a(
        data, cool="ugl_dom", path=FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json"
    )


def _apply_oldpath_bj01_rev_a(data: dict) -> None:
    """Fill cool=bj01_rev from F_OLDPATH_BJ01_REV_A_SEED.json。"""
    _apply_oldpath_bar_cool_a(
        data, cool="bj01_rev", path=FLOW / "F_OLDPATH_BJ01_REV_A_SEED.json"
    )


def _apply_oldpath_bj01_ps60_a(data: dict) -> None:
    """Fill cool=bj01_ps60 from F_OLDPATH_BJ01_PS60_A_SEED.json。"""
    _apply_oldpath_bar_cool_a(
        data, cool="bj01_ps60", path=FLOW / "F_OLDPATH_BJ01_PS60_A_SEED.json"
    )


def _apply_oldpath_bj01_ps60_h1div_a(data: dict) -> None:
    """Fill cool=bj01_ps60_h1div from F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json。"""
    _apply_oldpath_bar_cool_a(
        data,
        cool="bj01_ps60_h1div",
        path=FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json",
    )


def _apply_oldpath_bj01_mm03_a(data: dict) -> None:
    """Fill cool=bj01_mm03 from F_OLDPATH_BJ01_MM03_A_SEED.json。"""
    _apply_oldpath_bar_cool_a(
        data, cool="bj01_mm03", path=FLOW / "F_OLDPATH_BJ01_MM03_A_SEED.json"
    )


def _apply_oldpath_bar_cool_a(data: dict, *, cool: str, path: Path) -> None:
    if not path.exists():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    for star, blob in (raw or {}).items():
        if star not in ACTIVE_STARS or not isinstance(blob, dict):
            continue
        if cool in blob and isinstance(blob[cool], dict):
            months = blob[cool]
        elif any(k in MONTHS for k in blob):
            months = blob
        else:
            continue
        for m, cell in months.items():
            if m not in MONTHS:
                continue
            if not isinstance(cell, dict) or cell.get("eq") is None:
                continue
            merge_cell(
                data, star, cool, m, _normalize_cell(cell) or _cell(float(cell["eq"]))
            )


def build() -> dict:
    data: dict = {}
    kicked_v = set(load_kicked_variants())
    wipe = _wipe_ac_months()
    # seed (skipped for active stars when wipe — cells stay — until sidecar fill)
    for star, cools in SEED.items():
        if star not in ACTIVE_STARS:
            continue
        if wipe:
            continue
        for cool, months in cools.items():
            for m, cell in months.items():
                merge_cell(data, star, cool, m, _normalize_cell(cell) or _cell(0.0))

    # overlay from json (authoritative when present); skip active under wipe
    for star, cools in load_json_results().items():
        if star not in ACTIVE_STARS:
            continue
        if wipe:
            continue
        for cool, months in cools.items():
            for m, cell in months.items():
                merge_cell(data, star, cool, m, cell)

    # wipe: ugl_dom sidecar 为现网 A 基线；旧 1m/1s/1H 仅附录或种子留档
    _apply_sidefix_baseline_a(data)
    _apply_oldpath_retest_a(data)
    # 旧基线1m 已踢：不再写入 living（sidecar 文件仍保留）
    _apply_oldpath_ugl_dom_a(data)
    # 打板 bj01_* 已迁 F_D_STARS_LEDGER；A 台账不再写入 living（sidecar 仍留）

    for k in list(data.keys()):
        if k not in ACTIVE_STARS:
            data.pop(k, None)

    # auto-kick any variant with known dec25 < DEC_CUT or jan26 < JAN_CUT
    # bj01_* 是独立开板栈（用户要求进台账对照），不走旧 Dec/Jan 门檻
    for star in list(data.keys()):
        for cool in list((data.get(star) or {}).keys()):
            # bj01_* 与现基线 ugl_dom（2026-10-12 起就是打板栈）不走旧 Dec/Jan 400 门。
            if str(cool).startswith("bj01") or cool == "ugl_dom":
                continue
            tag = _tag(star, cool)
            dec = _normalize_cell((data.get(star) or {}).get(cool, {}).get("dec25"))
            jan = _normalize_cell((data.get(star) or {}).get(cool, {}).get("jan26"))
            if dec and float(dec["eq"]) < DEC_CUT - 1e-9:
                kicked_v.add(tag)
            if jan and float(jan["eq"]) < JAN_CUT - 1e-9:
                kicked_v.add(tag)

    # living rows = not kicked; 仅主基线 cool（现网 = 1m）
    living: dict = {}
    kicked_rows: dict = {}
    for star, cools in data.items():
        for cool, months in cools.items():
            if cool not in MAJORS_BAR_COOLS:
                continue
            tag = _tag(star, cool)
            if tag in kicked_v:
                kicked_rows.setdefault(star, {})[cool] = months
            else:
                living.setdefault(star, {})[cool] = months

    _backfill_dd_tree(living)
    _backfill_dd_tree(kicked_rows)

    evidence: list[str] = []
    seen: set[str] = set()
    for star in ACTIVE_STARS:
        for cool in MAJORS_BAR_COOLS:
            row = (living.get(star) or {}).get(cool) or {}
            for m in MONTHS:
                cell = _normalize_cell(row.get(m))
                if not cell:
                    continue
                for s in cell["src"]:
                    if s not in seen:
                        seen.add(s)
                        evidence.append(s)

    legacy_ref = _load_or_build_legacy_ref_a()
    kicked_1h = _load_kicked_baseline_1h_a()
    kicked_1s = _load_kicked_baseline_1s_a()

    return {
        "active_stars": list(ACTIVE_STARS),
        "backup_stars": list(BACKUP_STARS),
        "backup_data": {
            star: (
                _load_livebug_a_sidecar()
                if star == "a5g05_cs2_mfb10_livebug_short"
                else (SEED.get(star) or {})
            )
            for star in BACKUP_STARS
        },
        "backup_note": (
            "2026-09-25 踢备用：livebug_short 与基线复测一致（long≈0 下 force_entry_short 空操作），停测。"
        ),
        "backup_recommend": {},
        "kicked": list(KICKED),
        "kicked_variants": sorted(kicked_v),
        "dec_cut": DEC_CUT,
        "jan_cut": JAN_CUT,
        "mar_cut": MAR_CUT,
        "months": list(MONTHS),
        "cools": list(COOLS),
        "seed_equity": 500,
        "wipe_ac_months": wipe,
        "legacy_ref": legacy_ref,
        "legacy_ref_note": (
            "wipe 前旧月末权益（SEED+历史包，基线1H 老路径）；仅参考，不参与合计/选参。"
        ),
        "kicked_baseline_1h": kicked_1h,
        "kicked_baseline_1h_note": (
            "已踢基线1H（wipe 后测：主流/divx 仅 1H）；仅参考，不参与合计/选参。"
        ),
        "kicked_baseline_1s": kicked_1s,
        "kicked_baseline_1s_note": (
            "原台账「基线1s」与现网基线1m 同轨（BT_FINE_BAR=1m）；"
            "数已 promote 进主格，不再重复附录。"
        ),
        "note": (
            "Wipe 重测中：格内仅新测 eq(dd)；合计/链式用新测。"
            if wipe
            else (
                "格内：旧eq(dd)/复测eq(dd)；左边旧数不动，右边复测可覆盖。"
                "合计/链式只算左边旧数。Dec|Jan eq<400 → kicked。"
                "Rebuild: python scripts/_rebuild_stars_ledger.py"
            )
        ),
        "cell_format_note": (
            "eq(dd); wipe refill authoritative"
            if wipe
            else "old(dd)/retest(dd); sum uses old only"
        ),
        "evidence_files": evidence,
        "data": living,
        "kicked_data": kicked_rows,
        "stack_note": (
            "在册只留 a5g05_cs2_mfb10。"
            "已踢 dsl2_mfb10 / mfb10（用户）、h1、dsl2 a8/a10、cs2 a10、mfb10 a8、flong_nfl。"
            "Apr≥520；Jun 崩交 B。仍 long=0。"
            "2026-09-25 踢备用 livebug_short。"
            "2026-09-25 踢基线1H；曾升 1s；2026-09-27 主基线改 1m（现价1m）；1s 入附录。"
            "2026-09-26 踢旁轨 ugs/ugl/ull/uls；试 ugl_dom。"
            "2026-09-27 台账去掉 24年1月、24年2月（无1秒）。"
            "2026-09-27 26年5–8月基线1m与涨强多换新测（已收盘1m主流/脱钩，小时内开仓1秒）。2026-09-28 26年4月换新测（秒级和已收盘1分钟差超过5%则丢掉，落到15s/30s）。2026-09-28 A基线台账改为追踪间距1%（过门，实盘未改）；A涨强多台账改为涨榜数量至少多3且振幅≥2倍（间距仍0.5%）。2026-09-29 结构刀过门（实盘未改）。2026-09-28 A确认日与平常日追踪启动对调（确认5%/平常3%，过门，实盘未改）。2026-09-28 用户要求四本确认日追踪对调都进台账（A基线确认5%/平常3%；C确认7%/平常5%。A基线与C两本未过最差月门仍写入，实盘未改）。"
            "2026-09-29 踢旧基线1m；涨强多 ugl_dom 升为 A 唯一基线。"
            "A/C 独立选参（双向）：对 A 有用可只挂 A，对 A 无用 A 不留；对 C 同理。"
            "2026-10-01 打板（bj01）整栈迁独立 D 台账 `F_D_STARS_LEDGER`；A 只留 ugl_dom。"
            "2026-10-08 A 基线改为与 D 同栈，只改每小时开仓和 8 仓固定保证金（总权益×0.9/8）。"
            "2026-10-12 用户定月列只留 25年10月–26年9月，并按该栈重测（每小时 0–23，总仓 8、每仓总权益×0.9/8、一波可补到 8）。"
            "实盘 D：recommend_F_D_bj01_ps60_h1div.json。"
            + (" wipe：月末权益以 ugl_dom sidecar 为准。" if wipe else "")
        ),
        "pending_queue": list(PENDING_QUEUE),
        "cell_format": "eq(dd%)" if wipe else "eq(dd%) / eq_retest",
        "majors_bar_cools": list(MAJORS_BAR_COOLS),
        "kicked_majors_bar_cools": list(KICKED_MAJORS_BAR_COOLS),
    }


def render_md(ledger: dict) -> str:
    kicked_set = set(ledger.get("kicked_variants") or [])
    wipe = bool(ledger.get("wipe_ac_months"))
    cell_help = (
        "格内：新测 `eq(dd)`（wipe 重测；sidecar 为准）。"
        if wipe
        else "格内：`旧eq(dd)/复测eq(dd)`；左边旧数保留，右边复测可覆盖；合计/链式只用左边。"
    )
    lines = [
        "# F 明星台账（活页）",
        "",
        cell_help,
        "",
        "复利种子 500；`—` = 尚未测。格内格式：**末期权益(最大回撤%)**（有日线 CSV 则从旧跑补回撤，不重测）。",
        "合计 = 各月末期权益相加（每月独立种子 500）；链式复利 = 500×Π(月末/500)，按列从左到右跳过空月。",
        "版式：先摘要（合计/链式复利），再按半年拆开月表，避免单表过宽。",
        "踢变体：Dec|Jan eq<400 → `KICKED_VARIANTS`；踢星：改 `ACTIVE_STARS`。重建：`scripts/_rebuild_stars_ledger.py`。",
        "",
        f"**在册星**：{', '.join(ledger['active_stars'])}",
        f"**备用星**：{', '.join(ledger.get('backup_stars') or []) or '（无）'}",
        f"**已踢星**：{', '.join(ledger['kicked']) or '（无）'}",
        f"**Dec门檻**：eq<{ledger.get('dec_cut', 400):.0f} 变体出局",
        f"**Jan门檻**：eq<{ledger.get('jan_cut', 400):.0f} 变体出局",
        f"**Mar门檻**：eq<{ledger.get('mar_cut', 400):.0f} 无 mfb 整星出局",
        f"**已踢变体**：{', '.join(ledger.get('kicked_variants') or []) or '（无）'}",
        f"**栈备注**：{ledger.get('stack_note') or '—'}",
        f"**在册待测**：{len(ledger.get('pending_queue') or [])} 项（见下表）",
        "",
        "## 摘要（合计 / 链式复利）",
        "",
        "| 明星 | 变体 | 合计 | 链式复利 |",
        "|------|------|------:|------:|",
    ]
    data = ledger["data"]
    eq0 = float(ledger.get("seed_equity") or 500)
    # precompute per (star,cool) row metrics
    living_rows: list[tuple[str, str, dict, str, str]] = []
    for star in ledger["active_stars"]:
        for cool in ledger.get("majors_bar_cools") or MAJORS_BAR_COOLS:
            tag = _tag(star, cool)
            if tag in kicked_set:
                continue
            row = (data.get(star) or {}).get(cool) or {}
            # wipe/empty: still show 基线1s row as —
            s = 0.0
            n = 0
            chain_eqs: list[float] = []
            for m in MONTHS:
                cell = _normalize_cell(row.get(m))
                if not cell:
                    continue
                s += cell["eq"]
                n += 1
                chain_eqs.append(float(cell["eq"]))
            cool_s = _cool_label(cool)
            sum_s = f"{s:.1f}" if n else "—"
            cc = chain_compound(chain_eqs, eq0)
            chain_s = f"{cc:.1f}" if cc is not None else "—"
            living_rows.append((star, cool_s, row, sum_s, chain_s))
            lines.append(f"| {star} | {cool_s} | {sum_s} | {chain_s} |")

    # Backup stars: same summary + month tables (cool=备用)
    bstars = list(ledger.get("backup_stars") or [])
    bdata = ledger.get("backup_data") or {}
    for star in bstars:
        row = (bdata.get(star) or {}).get("") or {}
        if not row:
            # flat month map without cool nest
            raw = bdata.get(star) or {}
            if any(k in MONTHS for k in raw):
                row = raw
        if not row:
            continue
        s = 0.0
        n = 0
        chain_eqs: list[float] = []
        for m in MONTHS:
            cell = _normalize_cell(row.get(m))
            if not cell:
                continue
            s += cell["eq"]
            n += 1
            chain_eqs.append(float(cell["eq"]))
        sum_s = f"{s:.1f}" if n else "—"
        cc = chain_compound(chain_eqs, eq0)
        chain_s = f"{cc:.1f}" if cc is not None else "—"
        living_rows.append((star, "备用", row, sum_s, chain_s))
        lines.append(f"| {star} | 备用 | {sum_s} | {chain_s} |")

    for chunk in month_chunks(MONTHS, 6):
        zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
        lines += [
            "",
            f"## 月表 {zh0}–{zh1}",
            "",
        ]
        hdrs = [month_zh(m) for m in chunk]
        lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
        lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
        for star, cool_s, row, _sum_s, _chain_s in living_rows:
            cells = []
            for m in chunk:
                cell = _normalize_cell(row.get(m))
                if not cell:
                    cells.append("—")
                else:
                    cells.append(
                        fmt_eq_dd(
                            cell["eq"],
                            cell.get("dd"),
                            eq_legacy=cell.get("eq_legacy"),
                            dd_legacy=cell.get("dd_legacy"),
                            eq_retest=cell.get("eq_retest"),
                            dd_retest=cell.get("dd_retest"),
                        )
                    )
            lines.append(f"| {star} | {cool_s} | " + " | ".join(cells) + " |")

    # 在册待测
    pending = ledger.get("pending_queue") or []
    lines.append("")
    lines.append("## 在册待测（基线 slday + 插件）")
    lines.append("")
    lines.append("底座：rcfe 栈 + `short_sl_board_cool_bj_day` + `major_flat_short_cool_h=2`。测完 Jan>400 升星；`fill_only` = 已在册只补缺月。")
    lines.append("")
    lines.append("| 标签 | 缺窗 | 备注 | 插件摘要 |")
    lines.append("|------|------|------|----------|")
    for p in pending:
        tag = str(p.get("tag") or "")
        need = ",".join(p.get("need") or []) or "—"
        note = str(p.get("note") or "")
        ov = p.get("overlay") or {}
        bits = []
        if "trail_arm" in ov:
            bits.append(f"arm={ov['trail_arm']}")
        if "trail_gap" in ov:
            bits.append(f"gap={ov['trail_gap']}")
        if ov.get("daily_sl_cap"):
            bits.append(f"dsl{int(ov['daily_sl_cap'])}")
        if ov.get("consec_sl_cap"):
            bits.append(f"cs{int(ov['consec_sl_cap'])}")
        if ov.get("major_flat_min_btc"):
            bits.append(f"mfb={ov['major_flat_min_btc']}")
        if ov.get("skip_short_after_btc_h1_thr"):
            bits.append(f"h1={ov['skip_short_after_btc_h1_thr']}")
        if ov.get("major_flat_only_if_flow_long"):
            bits.append("flong")
        if ov.get("flat_loss_bj_open") is False:
            bits.append("nfl")
        if p.get("fill_only"):
            bits.append("fill_only")
        lines.append(f"| `{tag}` | {need} | {note} | {', '.join(bits) or '—'} |")

    kd = ledger.get("kicked_data") or {}
    # Prefer explicit kicked list + known Dec/Jan/Mar eqs from KICKED_VARIANTS.json
    kv_path = ROOT / SRC["kicked_variants"]
    kicked_eq_dec: dict = {}
    kicked_eq_jan: dict = {}
    kicked_eq_mar: dict = {}
    if kv_path.exists():
        try:
            raw_kv = json.loads(kv_path.read_text(encoding="utf-8"))
            kicked_eq_dec = dict(raw_kv.get("kicked_eq_dec") or raw_kv.get("kicked_eq") or {})
            kicked_eq_jan = dict(raw_kv.get("kicked_eq_jan") or {})
            kicked_eq_mar = dict(raw_kv.get("kicked_eq_mar") or {})
        except Exception:
            pass
    lines.append("")
    lines.append("## 已踢变体（Dec|Jan|Mar<400）")
    lines.append("")
    lines.append(
        f"| 变体 | {month_zh('dec25')} | {month_zh('jan26')} | {month_zh('mar26')} | 备注 |"
    )
    lines.append("|------|------:|------:|------:|------|")
    for tag in sorted(kicked_set):
        dec_v = kicked_eq_dec.get(tag)
        jan_v = kicked_eq_jan.get(tag)
        mar_v = kicked_eq_mar.get(tag)
        # fallback from kicked_data if present
        if dec_v is None or jan_v is None or mar_v is None:
            for star in list(ledger["active_stars"]) + list(ledger.get("kicked") or []):
                for cool in ledger["cools"]:
                    if _tag(star, cool) != tag:
                        continue
                    row = (kd.get(star) or {}).get(cool) or {}
                    if dec_v is None:
                        d = _normalize_cell(row.get("dec25"))
                        if d:
                            dec_v = d["eq"]
                    if jan_v is None:
                        j = _normalize_cell(row.get("jan26"))
                        if j:
                            jan_v = j["eq"]
                    if mar_v is None:
                        mcell = _normalize_cell(row.get("mar26"))
                        if mcell:
                            mar_v = mcell["eq"]
        dec_s = f"{float(dec_v):.1f}" if dec_v is not None else "—"
        jan_s = f"{float(jan_v):.1f}" if jan_v is not None else "—"
        mar_s = f"{float(mar_v):.1f}" if mar_v is not None else "—"
        why = []
        if dec_v is not None and float(dec_v) < float(ledger.get("dec_cut") or 400) - 1e-9:
            why.append("Dec")
        if jan_v is not None and float(jan_v) < float(ledger.get("jan_cut") or 400) - 1e-9:
            why.append("Jan")
        if mar_v is not None and float(mar_v) < float(ledger.get("mar_cut") or 400) - 1e-9:
            why.append("Mar")
        if not why:
            why.append("star")
        lines.append(f"| {tag} | {dec_s} | {jan_s} | {mar_s} | {'+'.join(why)} gate OUT |")

    lines.append("")
    lines.append("## 证据索引（按格，在册）")
    lines.append("")
    lines.append("| 明星 | 变体 | 月 | 权益 | 来源文件 |")
    lines.append("|------|------|----|---:|----------|")
    for star in ledger["active_stars"]:
        for cool in ledger["cools"]:
            if _tag(star, cool) in kicked_set:
                continue
            row = (data.get(star) or {}).get(cool) or {}
            for m in MONTHS:
                cell = _normalize_cell(row.get(m))
                if not cell:
                    continue
                cool_s = _cool_label(cool)
                srcs = "<br>".join(f"`{s}`" for s in cell.get("src") or [])
                lines.append(
                    f"| {star} | {cool_s} | {month_zh(m)} | {cell['eq']:.1f} | {srcs} |"
                )

    lines.append("")
    lines.append("## 证据文件清单（去重）")
    lines.append("")
    for s in ledger.get("evidence_files") or []:
        exists = (ROOT / s.split("#")[0]).exists() if not s.startswith("http") else True
        mark = "OK" if exists else "MISSING"
        lines.append(f"- [{mark}] `{s}`")

    lines.append("")
    lines.append("## 在册变体清单")
    lines.append("")
    for star in ledger["active_stars"]:
        for cool in ledger["cools"]:
            tag = _tag(star, cool)
            if tag in kicked_set:
                continue
            row = (data.get(star) or {}).get(cool) or {}
            if not row:
                # pending Dec (e.g. only jan) still list if any cool not kicked and has any data elsewhere
                continue
            lines.append(f"- `{tag}`")

    # 已踢基线1H（wipe 后测）：附录，不进主表合计
    kicked_1h = ledger.get("kicked_baseline_1h") or {}
    if kicked_1h:
        lines.append("")
        lines.append("## 已踢：基线1H（wipe 后测）")
        lines.append("")
        lines.append(
            str(
                ledger.get("kicked_baseline_1h_note")
                or "主流/divx 仅 1H；已踢出主基线；仅对照，不参与合计/选参。"
            )
        )
        lines.append("")
        lines.append("| 明星 | 变体 | 合计 | 链式复利 |")
        lines.append("|------|------|------:|------:|")
        k1h_rows: list[tuple[str, str, dict, str, str]] = []
        for star in ledger["active_stars"]:
            cools = kicked_1h.get(star) or {}
            for cool in sorted(cools.keys(), key=lambda c: (c != "", c)):
                row = cools.get(cool) or {}
                if not row:
                    continue
                s = 0.0
                n = 0
                chain_eqs: list[float] = []
                for m in MONTHS:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        continue
                    s += cell["eq"]
                    n += 1
                    chain_eqs.append(float(cell["eq"]))
                cool_s = "已踢1H"
                sum_s = f"{s:.1f}" if n else "—"
                cc = chain_compound(chain_eqs, eq0)
                chain_s = f"{cc:.1f}" if cc is not None else "—"
                k1h_rows.append((star, cool_s, row, sum_s, chain_s))
                lines.append(f"| {star} | {cool_s} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(MONTHS, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 已踢1H 月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for star, cool_s, row, _s, _c in k1h_rows:
                cells = []
                for m in chunk:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(cell["eq"], cell.get("dd")))
                lines.append(f"| {star} | {cool_s} | " + " | ".join(cells) + " |")

    # 已踢基线1s（wipe 后测）：附录
    kicked_1s = ledger.get("kicked_baseline_1s") or {}
    if kicked_1s:
        lines.append("")
        lines.append("## 已踢：基线1s（wipe 后测）")
        lines.append("")
        lines.append(
            str(
                ledger.get("kicked_baseline_1s_note")
                or "主流/divx 现价曾用 1s；主基线改为 1m；仅对照。"
            )
        )
        lines.append("")
        lines.append("| 明星 | 变体 | 合计 | 链式复利 |")
        lines.append("|------|------|------:|------:|")
        k1s_rows: list[tuple[str, str, dict, str, str]] = []
        for star in ledger["active_stars"]:
            cools = kicked_1s.get(star) or {}
            for cool in sorted(cools.keys()):
                row = cools.get(cool) or {}
                if not row:
                    continue
                s = 0.0
                n = 0
                chain_eqs: list[float] = []
                for m in MONTHS:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        continue
                    s += cell["eq"]
                    n += 1
                    chain_eqs.append(float(cell["eq"]))
                cool_s = "已踢1s"
                sum_s = f"{s:.1f}" if n else "—"
                cc = chain_compound(chain_eqs, eq0)
                chain_s = f"{cc:.1f}" if cc is not None else "—"
                k1s_rows.append((star, cool_s, row, sum_s, chain_s))
                lines.append(f"| {star} | {cool_s} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(MONTHS, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 已踢1s 月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for star, cool_s, row, _s, _c in k1s_rows:
                cells = []
                for m in chunk:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(cell["eq"], cell.get("dd")))
                lines.append(f"| {star} | {cool_s} | " + " | ".join(cells) + " |")

    # wipe 前旧数：台账末尾参考（不进主表合计）
    legacy = ledger.get("legacy_ref") or {}
    if legacy:
        lines.append("")
        lines.append("## 参考：wipe 前旧月末权益（基线1H 老路径）")
        lines.append("")
        lines.append(
            str(
                ledger.get("legacy_ref_note")
                or "仅对照；不参与合计/选参/门檻。"
            )
        )
        lines.append("")
        lines.append("| 明星 | 变体 | 合计 | 链式复利 |")
        lines.append("|------|------|------:|------:|")
        leg_rows: list[tuple[str, str, dict, str, str]] = []
        for star in ledger["active_stars"]:
            cools = legacy.get(star) or {}
            for cool in sorted(cools.keys(), key=lambda c: (c != "", c)):
                row = cools.get(cool) or {}
                if not row:
                    continue
                s = 0.0
                n = 0
                chain_eqs: list[float] = []
                for m in MONTHS:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        continue
                    s += cell["eq"]
                    n += 1
                    chain_eqs.append(float(cell["eq"]))
                cool_s = _cool_label(cool) if cool in ("", "1m") else (cool or "基线1H")
                if cool == "":
                    cool_s = "旧1H"
                sum_s = f"{s:.1f}" if n else "—"
                cc = chain_compound(chain_eqs, eq0)
                chain_s = f"{cc:.1f}" if cc is not None else "—"
                leg_rows.append((star, cool_s, row, sum_s, chain_s))
                lines.append(f"| {star} | {cool_s} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(MONTHS, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 参考月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for star, cool_s, row, _s, _c in leg_rows:
                cells = []
                for m in chunk:
                    cell = _normalize_cell(row.get(m))
                    if not cell:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(cell["eq"], cell.get("dd")))
                lines.append(f"| {star} | {cool_s} | " + " | ".join(cells) + " |")

    lines.append("")
    lines.append("## 变更记录")
    lines.append("")
    lines.append("- 2026-09-19：建档 + Sep–Dec 已测数；开 Jan26 十五星。")
    lines.append("- 2026-09-19：每格补 `src` 证据路径；JSON 存 `{eq,src[]}`。")
    lines.append("- 2026-09-20：Dec<400 踢变体；回滚 sidefix；补跑缺 Dec 的 fc3/fc4。")
    lines.append(
        "- 2026-09-20：进星 a5g05_dsl2_mfb10 / a5g05_dsl2 / a5g10_dsl2（r4）；"
        "Jan<400 踢旧 rcfe* 整星；加 Jan 门檻。"
    )
    lines.append(
        "- 2026-09-20：凡 Jan>400 全进星 — 补 a5g08_dsl2 / a5g10_dsl2_mfb10 / "
        "a5g05_mfb10 / a5g10_cs2。"
    )
    lines.append(
        "- 2026-09-20：在册待测 — a5g08×{mfb,dsl2+mfb,cs2}；a5g05_cs2(±mfb)；"
        "a5g10_cs2_mfb10；以及 a5g05_mfb10/a5g10_cs2 补 Oct–Dec。"
    )
    lines.append(
        "- 2026-09-20：r5b 完 — a5g05_cs2 进星（Jan435）；"
        "a5g05_dsl2 Jan483.9（loss-only，仍未≥500）；Nov 门全未过（dsl2 Nov552）。"
    )
    lines.append(
        "- 2026-09-20：pending 32 窗完 — 五新星进册（cs2_mfb / dsl2_mfb / "
        "cs2_mfb10 / cs2 / mfb；Jan 401–457）；旧星缺窗补齐；待测清空。"
    )
    lines.append(
        "- 2026-09-21：13 星进 Feb26 — 全员≥1440；"
        "mfb 顶 a5g05_mfb10=4568 / a5g08_mfb10=4546；仍 long=0。"
    )
    lines.append(
        "- 2026-09-21：13 星进 Mar26 — 仅 mfb 系≥500（顶 a5g05_cs2_mfb10/"
        "dsl2_mfb10=548.6）；无 mfb 全员~320；未加 Mar 踢门。"
    )
    lines.append(
        "- 2026-09-21：踢无 mfb 六星（dsl2/cs2 × a5/a8/a10）；"
        "在册剩 7 颗 *mfb*；加 Mar 门檻 400。"
    )
    lines.append(
        "- 2026-09-21：7 星进 Apr26 — 全员≥520；"
        "顶 a5g05_mfb10=593.5 / a5g08_mfb10=580.7；仍 long=0。"
    )
    lines.append(
        "- 2026-09-21：7 星进 Jun26 — 全员崩（顶 cs2_mfb10=152.8，"
        "底 mfb10=118.7）；未加 Jun 踢门。"
    )
    lines.append(
        "- 2026-09-21：进星 Jun轻抬 `h1_1pct`（207/549/546）与 "
        "`a5g05_mfb20_flong_nfl`（172/594/594）；Mar/Apr 不伤；"
        "待测补 Sep–Feb。"
    )
    lines.append(
        "- 2026-09-22：踢 `h1_1pct`（Feb965 腰斩且 Jun 仍<<400 / jh1 已弃）。"
        "`a5g05_mfb20_flong_nfl` 参考保留（异路径+链式复利强，Jul354 不据此踢）。"
    )
    lines.append(
        "- 2026-09-22：dsl2 族只留 `a5g05_dsl2_mfb10`；"
        "踢 `a5g08_dsl2_mfb10` / `a5g10_dsl2_mfb10`（同组合劣参）。"
    )
    lines.append(
        "- 2026-09-22：踢 `a5g10_cs2_mfb10` / `a5g08_mfb10`；"
        "cs2/mfb10 族各留 a5g05。"
    )
    lines.append(
        "- 2026-09-22：踢参考星 `a5g05_mfb20_flong_nfl`。"
    )
    lines.append(
        "- 2026-09-22：用户踢 `a5g05_dsl2_mfb10` / `a5g05_mfb10`；"
        "在册只留 `a5g05_cs2_mfb10`。"
    )
    lines.append(
        "- 2026-09-24：备用星 `a5g05_cs2_mfb10_livebug_short` "
        "（force_entry_short；may24=207.2 jan25=1470.1）；"
        "与在册同表（变体=备用），非实盘主推。"
    )
    lines.append(
        "- 2026-09-25：用户否决 sidefix 解锁 flip-long；台账回老路径"
        "（mar24=4015.2 long0）；停用 F_SIDEFIX_BASELINE_*；实盘 no-chase。"
    )
    lines.append(
        "- 2026-09-25：踢备用 `a5g05_cs2_mfb10_livebug_short`——"
        "与基线复测一致（long≈0 下 force_entry_short 空操作）；停备用测试，只续基线。"
    )
    lines.append(
        "- 2026-09-25：台账分轨曾开 **基线1H** / **基线1m**；"
        "同日踢出基线1H；随后主基线升 **基线1s**（现价1s last≈ticker），旧1m入附录。"
    )
    # Backup footnote only if still listed
    bstars = list(ledger.get("backup_stars") or [])
    bdata = ledger.get("backup_data") or {}
    if bstars:
        lines.append("")
        lines.append("## 备用星备注")
        lines.append("")
        lines.append(str(ledger.get("backup_note") or ""))
        recs = ledger.get("backup_recommend") or {}
        for star in bstars:
            if star in recs:
                lines.append(f"- `{star}` recommend：`{recs[star]}`（`live=false`）")
        lines.append("")
        lines.append("| 明星 | 月 | 权益 | 来源 |")
        lines.append("|------|----|---:|------|")
        for star in bstars:
            row = (bdata.get(star) or {}).get("") or {}
            if not row:
                raw = bdata.get(star) or {}
                if any(k in MONTHS for k in raw):
                    row = raw
            for m in MONTHS:
                cell = _normalize_cell(row.get(m)) if row else None
                if not cell:
                    continue
                srcs = "<br>".join(f"`{s}`" for s in (cell.get("src") or [])[:2])
                lines.append(
                    f"| {star} | {month_zh(m)} | {float(cell['eq']):.1f} | {srcs} |"
                )
        lines.append("")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    ledger = build()
    LEDGER_JSON.write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    LEDGER_MD.write_text(render_md(ledger), encoding="utf-8")
    print(LEDGER_MD.read_text(encoding="utf-8"))
    print(f"\nWrote {LEDGER_MD}")
    print(f"Wrote {LEDGER_JSON}")


if __name__ == "__main__":
    main()
