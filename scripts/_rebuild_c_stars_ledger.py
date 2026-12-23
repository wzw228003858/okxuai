#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild Strategy-C stars ledger (F_C_STARS_LEDGER).

C = A-supplement **role**, but live engine must be A-independent
(`cinv_indep` via `_bt_strategy_c_loop.py`). A/B/C → three programs.

Legacy: `t03_a7g15` kept as paper REF (thr03 A-family) until indep C PASS.
Do NOT treat thr03 as the live C engine.

Rebuild: python scripts/_rebuild_c_stars_ledger.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
LEDGER_JSON = FLOW / "F_C_STARS_LEDGER.json"
LEDGER_MD = FLOW / "F_C_STARS_LEDGER.md"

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
    # thr03 family kept for kicked display; living star is t03_a7g15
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
    # 2026-09-26 踢旁轨（弱于基线1s）
    "t03_a7g15_ugs",
    "t03_a7g15_ugl",
    "t03_a7g15_ull",
    "t03_a7g15_uls",
    # 2026-09-29 踢涨强多
    "t03_a7g15_ugl_dom",
    # 2026-09-30 踢旧基线1m；blag 升唯一基线
    "t03_a7g15_1m",
    # 2026-09-30 踢 blag5m；blag4 升唯一基线
    "t03_a7g15_blag",
]

# Living C: 唯一基线 = blag4滞后4m（叠 carry）。
ACTIVE_C_STARS: list[str] = [
    "t03_a7g15_blag4",
]

# 已踢基线（仍可从 sidecar 读附录）
KICKED_BASELINE_1H_C = "t03_a7g15"
KICKED_BASELINE_1S_C = "t03_a7g15_1s"
KICKED_BASELINE_1M_C = "t03_a7g15_1m"
KICKED_BASELINE_BLAG_C = "t03_a7g15_blag"

# 备用：2026-09-25 踢 — livebug_short ≡ 基线（long≈0 下 force_entry_short 空操作）
BACKUP_C_STARS: list[str] = []

NOTES: dict[str, str] = {
    "t03": "b0 base thr03_flong stack",
    "t03_a5g10": "b0 trail gap 1%",
    "t03_a5g15": "b0 trail gap 1.5%（族劣参降权）",
    "t03_a7g15": "已踢基线1H：主流 day_open + divx 现价只用 1H（附录）",
    "t03_a7g15_1m": "已踢基线1m：现价1m + thr_no_entry + carry（无 blag；2026-09-30 踢）",
    "t03_a7g15_blag": "已踢blag5m：相对BTC近5m滞后>0.5%顺延（2026-09-30 被 blag4 取代）",
    "t03_a7g15_blag4": "基线：相对BTC近4m滞后>0.5%顺延（叠 carry；2026-09-30 升唯一基线，实盘已开）",
    "t03_a7g15_ugl_dom": "已踢ugl_dom：日开涨达标且冻涨可开明显强于冻跌→冻涨开多（2026-09-29 踢）",
    "t03_a7g15_1s": "已踢1s：现价1s 对照附录",
    "t03_a7g15_ugs": "已踢ugs：冻涨幅榜开空",
    "t03_a7g15_ugl": "已踢ugl：冻涨幅榜开多",
    "t03_a7g15_ull": "已踢ull：冻跌幅榜开多",
    "t03_a7g15_uls": "已踢uls：冻跌幅榜开空",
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
    "a7fill24": "runs/bt_flows/F_stratB_a7fill24_s8_eq500_min200.json",
    "a7fill24_txt": "runs/bt_flows/F_stratB_a7fill24_s8_eq500_min200.txt",
    "a7fill_may26": "runs/bt_flows/F_stratB_a7fill_may26_s8_eq500_min200.json",
    "jmar": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jmar_s8_eq500_min100.json",
    "jmar_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jmar_s8_eq500_min100.txt",
    "jdir": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jdir_s8_eq500_min100.json",
    "jdir_txt": "runs/bt_flows/F_flip05_sl10_jun26_ovn_jdir_s8_eq500_min100.txt",
    "livebug_jan25": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.json",
    "livebug_jan25_txt": "runs/bt_flows/F_flip05_sl10_live_bug_short_jan25_s8_eq500_min100.txt",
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
    _ingest_json(ROOT / SRC["a7fill24"], data)
    _ingest_json(ROOT / SRC["a7fill_may26"], data)
    _ingest_b0_log(data)

    # Backup star cells: ingest all C_live_bug_short months from fill + prior
    fill_cands = sorted(
        (ROOT / "runs" / "bt_flows").glob(
            "F_flip05_sl10_live_bug_short_fill*_s8_eq500_min100.json"
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    bug_paths = []
    if (ROOT / SRC["livebug_jan25"]).exists():
        bug_paths.append(ROOT / SRC["livebug_jan25"])
    bug_paths.extend(fill_cands)
    # sidecar
    sc = ROOT / "runs" / "bt_flows" / "F_BACKUP_LIVEBUG_C_SEED.json"
    if sc.exists():
        try:
            raw_sc = json.loads(sc.read_text(encoding="utf-8"))
            months = raw_sc.get("t03_a7g15_livebug_short") or {}
            for lab, cell in months.items():
                if isinstance(cell, dict) and cell.get("eq") is not None:
                    data.setdefault("t03_a7g15_livebug_short", {})[lab] = dict(cell)
        except Exception:
            pass
    for bug_src in bug_paths:
        if not bug_src.exists():
            continue
        try:
            raw = json.loads(bug_src.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows = raw if isinstance(raw, list) else []
        for r in rows:
            if not isinstance(r, dict):
                continue
            if str(r.get("variant") or "") != "C_live_bug_short":
                continue
            lab = str(r.get("label") or "")
            if not lab or r.get("equity_end") is None or r.get("error"):
                continue
            if r.get("skipped_known"):
                continue
            srcs = [_rel(bug_src)]
            daily = r.get("daily_path")
            dd = None
            if daily:
                srcs.append(_rel(daily))
                dd = max_dd_from_daily(daily)
            if dd is None and r.get("max_dd") is not None:
                dd = float(r["max_dd"])
            data.setdefault("t03_a7g15_livebug_short", {})[lab] = _cell(
                float(r["equity_end"]), *srcs, dd=dd
            )

    # sidefix baseline DISABLED 2026-09-25 (old long≈0 path is authoritative)
    # sc_base = FLOW / "F_SIDEFIX_BASELINE_C_SEED.json"  # do not overlay

    wipe = (FLOW / "F_WIPE_AC_MONTHS").exists()
    legacy_snap = FLOW / "F_LEGACY_REF_C_SEED.json"
    legacy_ref: dict = {}
    if legacy_snap.exists():
        try:
            legacy_ref = json.loads(legacy_snap.read_text(encoding="utf-8"))
            if not isinstance(legacy_ref, dict):
                legacy_ref = {}
        except Exception:
            legacy_ref = {}
    if wipe:
        # First wipe: freeze pre-sidecar t03_a7g15 as legacy ref
        if not legacy_ref and isinstance(data.get("t03_a7g15"), dict):
            legacy_ref = {"t03_a7g15": dict(data["t03_a7g15"])}
            legacy_snap.write_text(
                json.dumps(legacy_ref, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        # Blank living C baseline rows; sidecars refill as authoritative eq
        data.pop("t03_a7g15", None)
        data.pop("t03_a7g15_1m", None)
        data.pop("t03_a7g15_1s", None)
        data.pop("t03_a7g15_ugs", None)
        data.pop("t03_a7g15_ugl", None)
        data.pop("t03_a7g15_ull", None)
        data.pop("t03_a7g15_uls", None)
        data.pop("t03_a7g15_ugl_dom", None)
    elif not legacy_ref and isinstance(data.get("t03_a7g15"), dict):
        # Non-wipe: still keep a frozen copy for appendix if missing
        legacy_ref = {"t03_a7g15": dict(data["t03_a7g15"])}
        legacy_snap.write_text(
            json.dumps(legacy_ref, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    # Oldpath: 1H/1s/1m 已踢（附录）；blag → 唯一主格
    kicked_baseline_1h: dict = {}
    kicked_baseline_1s: dict = {}
    kicked_baseline_1m: dict = {}
    kicked_baseline_blag: dict = {}
    sc_rt = FLOW / "F_OLDPATH_RETEST_C_SEED.json"
    if sc_rt.exists():
        try:
            raw_rt = json.loads(sc_rt.read_text(encoding="utf-8"))
        except Exception:
            raw_rt = {}
        for star, months in (raw_rt or {}).items():
            if star != KICKED_BASELINE_1H_C and star != "t03_a7g15":
                continue
            if not isinstance(months, dict):
                continue
            out_m: dict = {}
            for lab, cell in months.items():
                if not isinstance(cell, dict) or cell.get("eq") is None:
                    continue
                out_m[lab] = dict(cell)
            if out_m:
                kicked_baseline_1h[KICKED_BASELINE_1H_C] = out_m

    sc_1m = FLOW / "F_OLDPATH_1M_C_SEED.json"
    if sc_1m.exists():
        try:
            raw_1m = json.loads(sc_1m.read_text(encoding="utf-8"))
        except Exception:
            raw_1m = {}
        for star, months in (raw_1m or {}).items():
            if not isinstance(months, dict):
                continue
            # Living ACTIVE from this sidecar
            if star in ACTIVE_C_STARS:
                row = data.setdefault(star, {})
                for lab, cell in months.items():
                    if not isinstance(cell, dict) or cell.get("eq") is None:
                        continue
                    row[lab] = dict(cell)
                continue
            # Kicked 1m baseline → appendix + data (已踢表)
            if star in (KICKED_BASELINE_1M_C, "t03_a7g15_1m"):
                out_m: dict = {}
                for lab, cell in months.items():
                    if not isinstance(cell, dict) or cell.get("eq") is None:
                        continue
                    out_m[lab] = dict(cell)
                if out_m:
                    kicked_baseline_1m[KICKED_BASELINE_1M_C] = out_m
                    data.setdefault(KICKED_BASELINE_1M_C, {}).update(
                        {k: dict(v) for k, v in out_m.items()}
                    )
                continue
            # Kicked blag5m → appendix
            if star in (KICKED_BASELINE_BLAG_C, "t03_a7g15_blag"):
                out_m = {}
                for lab, cell in months.items():
                    if not isinstance(cell, dict) or cell.get("eq") is None:
                        continue
                    out_m[lab] = dict(cell)
                if out_m:
                    kicked_baseline_blag[KICKED_BASELINE_BLAG_C] = out_m
                    data.setdefault(KICKED_BASELINE_BLAG_C, {}).update(
                        {k: dict(v) for k, v in out_m.items()}
                    )

    sc_1s = FLOW / "F_OLDPATH_1S_C_SEED.json"
    # 原 1S 已 promote 为基线1m（同轨）→ 不进踢出附录重复
    if False and sc_1s.exists():
        try:
            raw_1s = json.loads(sc_1s.read_text(encoding="utf-8"))
        except Exception:
            raw_1s = {}
        for star, months in (raw_1s or {}).items():
            if star not in (KICKED_BASELINE_1S_C, "t03_a7g15_1s"):
                continue
            if not isinstance(months, dict):
                continue
            out_m: dict = {}
            for lab, cell in months.items():
                if not isinstance(cell, dict) or cell.get("eq") is None:
                    continue
                out_m[lab] = dict(cell)
            if out_m:
                kicked_baseline_1s[KICKED_BASELINE_1S_C] = out_m

    sc_ugs = FLOW / "F_OLDPATH_UGS_C_SEED.json"
    if sc_ugs.exists():
        try:
            raw_ugs = json.loads(sc_ugs.read_text(encoding="utf-8"))
        except Exception:
            raw_ugs = {}
        for star, months in (raw_ugs or {}).items():
            if star not in ACTIVE_C_STARS:
                continue
            if not isinstance(months, dict):
                continue
            row = data.setdefault(star, {})
            for lab, cell in months.items():
                if not isinstance(cell, dict) or cell.get("eq") is None:
                    continue
                row[lab] = dict(cell)

    for kind, star_name in (
        ("ugl_dom", "t03_a7g15_ugl_dom"),
    ):
        sc_p = FLOW / f"F_OLDPATH_{kind.upper()}_C_SEED.json"
        if not sc_p.exists():
            continue
        try:
            raw_k = json.loads(sc_p.read_text(encoding="utf-8"))
        except Exception:
            raw_k = {}
        for star, months in (raw_k or {}).items():
            if star not in ACTIVE_C_STARS:
                continue
            if not isinstance(months, dict):
                continue
            row = data.setdefault(star, {})
            for lab, cell in months.items():
                if not isinstance(cell, dict) or cell.get("eq") is None:
                    continue
                row[lab] = dict(cell)

    if "t03" in data:
        ref = data.setdefault("ref_thr03_flong", {})
        for lab, cell in data["t03"].items():
            if lab not in ref:
                c = dict(cell)
                srcs = list(c.get("src") or [])
                srcs.append("alias:t03/b0")
                c["src"] = srcs
                ref[lab] = c

    # Living t03_a7g15_* rails (1s/ugs/ugl/ull/uls): keep on ledger for fill/compare.
    # Crash SYNC still shows as gate flags; only manual KICKED removes them.
    auto_sync: list[str] = []
    for star in ACTIVE_C_STARS:
        if star in KICKED:
            continue
        if star.startswith("t03_a7g15_"):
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
    active = [s for s in ACTIVE_C_STARS if s not in kicked_set]
    kicked = [s for s in ACTIVE_C_STARS if s in kicked_set] + [
        s for s in kicked_set if s not in ACTIVE_C_STARS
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

    # 无 1 秒的月不进台账（种子文件仍留数）。
    for _star, _months in list(data.items()):
        if isinstance(_months, dict):
            _months.pop("jan24", None)
            _months.pop("feb24", None)
    for _blob in (kicked_baseline_1h, kicked_baseline_1s, kicked_baseline_1m, legacy_ref):
        if not isinstance(_blob, dict):
            continue
        for _months in _blob.values():
            if isinstance(_months, dict):
                _months.pop("jan24", None)
                _months.pop("feb24", None)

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
            "framing": "a_supplement",
            "crash_help": "C_eq > A_eq",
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
        "legacy_ref": legacy_ref,
        "legacy_ref_note": (
            "wipe 前旧月末权益（t03_a7g15 老路径 ingest）；仅参考，不参与合计/过门。"
        ),
        "kicked_baseline_1h": kicked_baseline_1h,
        "kicked_baseline_1h_note": (
            "已踢基线1H t03_a7g15（wipe 后测：主流/divx 仅 1H）；仅参考，不参与合计/过门。"
        ),
        "kicked_baseline_1s": kicked_baseline_1s,
        "kicked_baseline_1s_note": (
            "原「基线1s」曾与基线1m 同轨；现网已升 blag；1s 不进主表。"
        ),
        "kicked_baseline_1m": kicked_baseline_1m,
        "kicked_baseline_1m_note": (
            "已踢基线1m t03_a7g15_1m（carry 无 blag）；2026-09-30 踢，仅参考，不参与合计/过门。"
        ),
        "kicked_baseline_blag": kicked_baseline_blag,
        "kicked_baseline_blag_note": (
            "已踢 blag5m t03_a7g15_blag；2026-09-30 被 blag4 取代，仅参考，不参与合计/过门。"
        ),
        "evidence": data,
        "backup_stars": list(BACKUP_C_STARS),
        "backup_data": {
            s: data.get(s) or {}
            for s in BACKUP_C_STARS
        },
        "backup_note": (
            "2026-09-25 踢备用：livebug_short ≡ 基线，停测。"
        ),
        "backup_recommend": {},
        "stack_note": (
            "C=A补充角色；活引擎必须独立(cinv_indep)。"
            "**2026-09-30 主基线升 t03_a7g15_blag4**（相对BTC近4m滞后>0.5%顺延；叠 carry；实盘已开）；"
            "踢 blag5m 与旧基线1m。"
            "2026-09-29 踢 ugl_dom 涨强多。"
            "2026-09-27 主基线曾 1s→1m；1s 入附录。A/C 独立选参（双向）。"
            "2026-09-26 踢旁轨 ugs/ugl/ull/uls（弱于基线）。"
            "2026-09-25 踢基线1H → 附录。"
            "崩月对照HELP/SYNC；t03_a7g15_* 在册星不因单月 SYNC 自动踢。"
            "2026-09-25 踢备用 livebug_short。"
            "2026-09-27 台账去掉 24年1月、24年2月（无1秒）。"
            "2026-09-27 26年5–8月基线1m与涨强多换新测（已收盘1m主流/脱钩，小时内开仓1秒）。"
            "2026-09-28 26年4月换新测（秒级和已收盘1分钟差超过5%则丢掉，落到15s/30s）。"
            "2026-09-28 A基线台账改为追踪间距1%（过门，实盘未改）；A涨强多台账改为涨榜数量至少多3且振幅≥2倍（间距仍0.5%）。"
            "2026-09-29 结构刀过门（实盘未改）。"
            "2026-09-28 用户要求四本确认日追踪对调都进台账（C基线与C涨强多确认7%/平常5%，未过最差月门仍写入，实盘未改）。"
        ),
    }
    return payload


def _c_star_variant(star: str) -> tuple[str, str]:
    """Split C star id into (stem, variant label) for table display (align A)."""
    s = str(star or "")
    # longest suffix first
    for suf, lab in (
        ("_ugl_dom", "ugl_dom涨强多"),
        ("_blag4", "基线blag4"),
        ("_blag", "已踢blag5m"),
        ("_livebug_short", "备用"),
        ("_ugs", "ugs涨空"),
        ("_ugl", "ugl涨多"),
        ("_ull", "ull跌多"),
        ("_uls", "uls跌空"),
        ("_1m", "已踢基线1m"),
        ("_1s", "已踢1s"),
    ):
        if s.endswith(suf):
            return s[: -len(suf)], lab
    # bare t03_a7g15 = kicked 1H baseline
    if s == "t03_a7g15":
        return "t03_a7g15", "已踢1H"
    return s, "—"


def render_md(payload: dict) -> str:
    months = payload["months"]
    a_line = " / ".join(
        f"{_month_header(m)}={A_EQ[m]:.0f}" for m in months if m in A_EQ
    )
    lines = [
        "# F Strategy C 明星台账（A补充）",
        "",
        "复利种子 500；与 A **同时跑**。`—` = 尚未测。格内：**末期权益(最大回撤%)**（有日线则补，不重测）。",
        "合计 = 各月末期相加；链式复利 = 500×Π(月末/500)，按列从左到右跳过空月。",
        "版式：先摘要（合计/链式复利），再按半年拆开月表，避免单表过宽。",
        "月列对齐 A 台账（`_rebuild_stars_ledger.MONTHS`）。",
        "",
        "**目标（保险）**：平常月可平/略亏（≥500 非必须）；崩月 `B>A`=HELP（不必盖满|A|）；"
        "满额对冲仅 STRONG 参考；拖累软上限 / 保费自伤要看。",
        f"**A 锚**：{a_line}",
        f"**拖累**：soft −{DRAG_SOFT:.0f}U（eq<{EQ0 - DRAG_SOFT:.0f}=DRAG）；"
        f"hard −{DRAG_HARD:.0f}U（eq<{EQ0 - DRAG_HARD:.0f}=COST）。",
        f"**STRONG 参考**：Jun≥{JUN_STRONG:.0f} / Aug≥{AUG_STRONG:.0f}（非硬门）。",
        "踢规则：崩月 SYNC（C≤A）或 `KICKED`；**不因**平常月破保本踢。",
        f"**在册**：{', '.join(payload['active']) or '（空）'}",
        f"**备用**：{', '.join(payload.get('backup_stars') or []) or '（无）'}",
        f"**已踢**：{', '.join(payload['kicked']) or '（无）'}",
        f"**栈备注**：{payload['stack_note']}",
        "",
        "## 摘要（合计 / 链式复利）",
        "",
        "| 明星 | 变体 | 合计 | 链式复利 |",
        "|------|------|------:|------:|",
    ]
    rendered: list[tuple[str, str, dict, str, str]] = []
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
        stem, var = _c_star_variant(row["star"])
        rendered.append((stem, var, row["months"], sum_s, chain_s))
        lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")

    # Backup stars: same summary + month tables
    bstars = list(payload.get("backup_stars") or [])
    bdata = payload.get("backup_data") or {}
    for star in bstars:
        mcells = dict(bdata.get(star) or {})
        if not mcells:
            continue
        s = 0.0
        n = 0
        chain_eqs: list[float] = []
        for m in months:
            c = mcells.get(m)
            if c is None:
                continue
            s += float(c["eq"])
            n += 1
            chain_eqs.append(float(c["eq"]))
        sum_s = f"{s:.1f}" if n else "—"
        cc = chain_compound(chain_eqs, EQ0)
        chain_s = f"{cc:.1f}" if cc is not None else "—"
        stem, var = _c_star_variant(star)
        if var == "—":
            var = "备用"
        rendered.append((stem, var, mcells, sum_s, chain_s))
        lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")

    for chunk in month_chunks(months, 6):
        zh0, zh1 = _month_header(chunk[0]), _month_header(chunk[-1])
        hdrs = [_month_header(m) for m in chunk]
        lines += [
            "",
            f"## 月表 {zh0}–{zh1}",
            "",
            "| 明星 | 变体 | " + " | ".join(hdrs) + " |",
            "|------|------|" + "|".join(["------:"] * len(hdrs)) + "|",
        ]
        for stem, var, mcells, _s, _c in rendered:
            cells = []
            for m in chunk:
                c = mcells.get(m)
                if c is None:
                    cells.append("—")
                else:
                    cells.append(
                        fmt_eq_dd(
                            float(c["eq"]),
                            c.get("dd"),
                            eq_legacy=c.get("eq_legacy"),
                            dd_legacy=c.get("dd_legacy"),
                            eq_retest=c.get("eq_retest"),
                            dd_retest=c.get("dd_retest"),
                        )
                    )
            lines.append(f"| {stem} | {var} | " + " | ".join(cells) + " |")

    # Backup footnote (rows already in summary/month tables)
    if bstars:
        lines += [
            "",
            "## 备用星备注",
            "",
            str(payload.get("backup_note") or ""),
        ]
        recs = payload.get("backup_recommend") or {}
        for star in bstars:
            if star in recs:
                lines.append(f"- `{star}` recommend：`{recs[star]}`（`live=false`）")
        lines += [
            "",
            "| 明星 | 月 | 权益 | 来源 |",
            "|------|----|---:|------|",
        ]
        for star in bstars:
            row = bdata.get(star) or {}
            for m in months:
                c = row.get(m)
                if not c:
                    continue
                srcs = "<br>".join(f"`{s}`" for s in (c.get("src") or [])[:2])
                lines.append(
                    f"| {star} | {_month_header(m)} | {float(c['eq']):.1f} | {srcs} |"
                )
        lines.append("")
        lines.append(
            "未填：24年5月探针 C=98.3（污染，不作备用格）。"
        )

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
        "| 明星 | 变体 | 月 | 权益 | 来源 |",
        "|------|------|----|---:|------|",
    ]
    for row in payload["matrix"]:
        stem, var = _c_star_variant(row["star"])
        for m in months:
            c = row["months"].get(m)
            if not c:
                continue
            srcs = "<br>".join(f"`{s}`" for s in c.get("src") or [])
            lines.append(
                f"| {stem} | {var} | {month_zh(m)} | {c['eq']:.1f} | {srcs} |"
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
            f"| 明星 | 变体 | {hdr} | 原因 | 备注 |",
            f"|------|------|{sep}|------|------|",
        ]
        for s in payload["kicked"]:
            stem, var = _c_star_variant(s)
            km = kicked_months.get(s) or {}
            cells = []
            for m in show_m:
                v = km.get(m)
                cells.append(f"{v:.1f}" if v is not None else "—")
            why = kicked_why.get(s) or "—"
            note = (NOTES.get(s) or "—").replace("|", "/")
            lines.append(
                f"| {stem} | {var} | {' | '.join(cells)} | {why} | {note} |"
            )

    # 已踢基线1H（wipe 后测）
    kicked_1h = payload.get("kicked_baseline_1h") or {}
    if kicked_1h:
        eq0_k = float(payload.get("eq0") or EQ0)
        months_k = list(payload.get("months") or MONTHS)
        lines += [
            "",
            "## 已踢：基线1H（wipe 后测）",
            "",
            str(
                payload.get("kicked_baseline_1h_note")
                or "t03_a7g15 主流/divx 仅 1H；已踢出主基线；仅对照。"
            ),
            "",
            "| 明星 | 变体 | 合计 | 链式复利 |",
            "|------|------|------:|------:|",
        ]
        k1h_rows: list[tuple[str, str, dict, str, str]] = []
        for star in sorted(kicked_1h.keys()):
            row = kicked_1h.get(star) or {}
            if not isinstance(row, dict) or not row:
                continue
            s = 0.0
            n = 0
            chain_eqs: list[float] = []
            for m in months_k:
                c = row.get(m)
                if not c or c.get("eq") is None:
                    continue
                s += float(c["eq"])
                n += 1
                chain_eqs.append(float(c["eq"]))
            sum_s = f"{s:.1f}" if n else "—"
            cc = chain_compound(chain_eqs, eq0_k)
            chain_s = f"{cc:.1f}" if cc is not None else "—"
            stem, var = _c_star_variant(star)
            if var == "—":
                var = "已踢1H"
            k1h_rows.append((stem, var, row, sum_s, chain_s))
            lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(months_k, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 已踢1H 月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for stem, var, row, _s, _c in k1h_rows:
                cells = []
                for m in chunk:
                    c = row.get(m)
                    if not c or c.get("eq") is None:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(float(c["eq"]), c.get("dd")))
                lines.append(f"| {stem} | {var} | " + " | ".join(cells) + " |")

    # 已踢基线1s
    kicked_1s = payload.get("kicked_baseline_1s") or {}
    if kicked_1s:
        eq0_m = float(payload.get("eq0") or EQ0)
        months_m = list(payload.get("months") or MONTHS)
        lines += [
            "",
            "## 已踢：基线1s（wipe 后测）",
            "",
            str(
                payload.get("kicked_baseline_1s_note")
                or "t03_a7g15_1s 现价曾用 1s；主基线改为 1m；仅对照。"
            ),
            "",
            "| 明星 | 变体 | 合计 | 链式复利 |",
            "|------|------|------:|------:|",
        ]
        k1s_rows: list[tuple[str, str, dict, str, str]] = []
        for star in sorted(kicked_1s.keys()):
            row = kicked_1s.get(star) or {}
            if not isinstance(row, dict) or not row:
                continue
            s = 0.0
            n = 0
            chain_eqs: list[float] = []
            for m in months_m:
                c = row.get(m)
                if not c or c.get("eq") is None:
                    continue
                s += float(c["eq"])
                n += 1
                chain_eqs.append(float(c["eq"]))
            sum_s = f"{s:.1f}" if n else "—"
            cc = chain_compound(chain_eqs, eq0_m)
            chain_s = f"{cc:.1f}" if cc is not None else "—"
            stem, var = _c_star_variant(star)
            if var == "—":
                var = "已踢1s"
            k1s_rows.append((stem, var, row, sum_s, chain_s))
            lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(months_m, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 已踢1s 月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for stem, var, row, _s, _c in k1s_rows:
                cells = []
                for m in chunk:
                    c = row.get(m)
                    if not c or c.get("eq") is None:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(float(c["eq"]), c.get("dd")))
                lines.append(f"| {stem} | {var} | " + " | ".join(cells) + " |")

    # 已踢基线1m（2026-09-30）
    kicked_1m = payload.get("kicked_baseline_1m") or {}
    if kicked_1m:
        eq0_m1 = float(payload.get("eq0") or EQ0)
        months_m1 = list(payload.get("months") or MONTHS)
        lines += [
            "",
            "## 已踢：基线1m（carry 无 blag）",
            "",
            str(
                payload.get("kicked_baseline_1m_note")
                or "已踢基线1m；仅对照。"
            ),
            "",
            "| 明星 | 变体 | 合计 | 链式复利 |",
            "|------|------|------:|------:|",
        ]
        k1m_rows: list[tuple[str, str, dict, str, str]] = []
        for star in sorted(kicked_1m.keys()):
            row = kicked_1m.get(star) or {}
            if not isinstance(row, dict) or not row:
                continue
            s = 0.0
            n = 0
            chain_eqs: list[float] = []
            for m in months_m1:
                c = row.get(m)
                if not c or c.get("eq") is None:
                    continue
                s += float(c["eq"])
                n += 1
                chain_eqs.append(float(c["eq"]))
            sum_s = f"{s:.1f}" if n else "—"
            cc = chain_compound(chain_eqs, eq0_m1)
            chain_s = f"{cc:.1f}" if cc is not None else "—"
            stem, var = _c_star_variant(star)
            if var == "—":
                var = "已踢基线1m"
            k1m_rows.append((stem, var, row, sum_s, chain_s))
            lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(months_m1, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 已踢1m 月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for stem, var, row, _s, _c in k1m_rows:
                cells = []
                for m in chunk:
                    c = row.get(m)
                    if not c or c.get("eq") is None:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(float(c["eq"]), c.get("dd")))
                lines.append(f"| {stem} | {var} | " + " | ".join(cells) + " |")

    # wipe 前旧数参考
    legacy = payload.get("legacy_ref") or {}
    if legacy:
        lines += [
            "",
            "## 参考：wipe 前旧月末权益（t03_a7g15 老路径）",
            "",
            str(
                payload.get("legacy_ref_note")
                or "仅对照；不参与合计/过门。"
            ),
            "",
            "| 明星 | 变体 | 合计 | 链式复利 |",
            "|------|------|------:|------:|",
        ]
        eq0 = float(payload.get("eq0") or EQ0)
        months = list(payload.get("months") or MONTHS)
        leg_rows: list[tuple[str, str, dict, str, str]] = []
        for star, mcells in legacy.items():
            if not isinstance(mcells, dict):
                continue
            s = 0.0
            n = 0
            chain_eqs: list[float] = []
            row: dict = {}
            for m in months:
                c = mcells.get(m)
                if not c or c.get("eq") is None:
                    continue
                row[m] = c
                s += float(c["eq"])
                n += 1
                chain_eqs.append(float(c["eq"]))
            sum_s = f"{s:.1f}" if n else "—"
            cc = chain_compound(chain_eqs, eq0)
            chain_s = f"{cc:.1f}" if cc is not None else "—"
            stem, var = _c_star_variant(star)
            if var == "—":
                var = "旧1H"
            leg_rows.append((stem, var, row, sum_s, chain_s))
            lines.append(f"| {stem} | {var} | {sum_s} | {chain_s} |")
        for chunk in month_chunks(months, 6):
            zh0, zh1 = month_zh(chunk[0]), month_zh(chunk[-1])
            lines += [
                "",
                f"### 参考月表 {zh0}–{zh1}",
                "",
            ]
            hdrs = [month_zh(m) for m in chunk]
            lines.append("| 明星 | 变体 | " + " | ".join(hdrs) + " |")
            lines.append("|------|------|" + "|".join(["------:"] * len(hdrs)) + "|")
            for stem, var, row, _s, _c in leg_rows:
                cells = []
                for m in chunk:
                    c = row.get(m)
                    if not c or c.get("eq") is None:
                        cells.append("—")
                    else:
                        cells.append(fmt_eq_dd(float(c["eq"]), c.get("dd")))
                lines.append(f"| {stem} | {var} | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## 重建",
        "",
        "```",
        "python scripts/_rebuild_c_stars_ledger.py",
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
