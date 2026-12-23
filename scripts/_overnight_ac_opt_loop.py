#!/usr/bin/env python3
"""Overnight A/C opt: diagnose loss mechanisms → targeted knives → RN until stopped.

NOT a trail_gap/arm knob twister. Each round:
  1) Diagnose from baseline dailies and F_trades_{tag}_{lab}.json
  2) Map dominant mech → structural knife (per-book)
  3) BT five months vs 基线1m refs; KEEP only if sumΔ>+5 and worstΔ≥−100
  4) KEEP overlays stack into that book's base for later rounds
  5) Write learnings; continue R(N+1)

Forbidden (never auto-propose):
  - unlock tight×flip / chase long
  - post_red / shrink-exposure cools
  - pure trail_arm / trail_gap alone
  - dual-book force-share of a one-sided KEEP

Env:
  BT_WORKERS=4
  BT_WINDOWS=jan24,feb24,jun26,jul26,aug26
  BT_MAX_ROUNDS=40          (default; stop after RN)
  BT_UNTIL_HOUR=10          (BJ hour; stop when local hour >= this, 0=off)
  BT_SKIP_R1=1              if soft05kp already verdictd
  BT_KEEP_TRADES=0          skip writing F_trades_{tag}_{lab}.json (default on)
  BT_TRADE_DAYS=2026-06-03  optional comma days; empty = all closes
  BT_DIAG_TRADES=1          also keep_trades top killers (slower)
"""
from __future__ import annotations

import csv
import gc
import json
import os
import subprocess
import sys
import time
import traceback
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
EQ0 = 500.0
LEVER = 5.0
WORKERS = max(1, int(os.environ.get("BT_WORKERS") or 4))
MONTHS_DEFAULT = ["jan24", "feb24", "jun26", "jul26", "aug26"]
TRACK = str(os.environ.get("BT_TRACK") or "1m").strip().lower()
if TRACK not in {"1m", "ugl_dom"}:
    raise SystemExit(f"BT_TRACK must be 1m or ugl_dom, got {TRACK}")
_TAG = "ugl_dom" if TRACK == "ugl_dom" else "1m"
STATE = FLOW / f"F_overnight_{_TAG}_opt_state.json"
LEARN = FLOW / "F_STRATEGY_LEARNINGS.md"
LOG = FLOW / f"F_overnight_{_TAG}_opt_loop.log"
DIAG_DIR = FLOW / f"_overnight_diag_{_TAG}"

BASE_A = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.008,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_regime_tight_block_entry": True,
    "flat_loss_bj_open": True,
    "majors_ref": "both",
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
    "major_up_thr_no_entry": True,
}
BASE_C = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
    "major_up_thr_no_entry": True,
    # Ledger 基线1m C is divx 2%. Runner kw defaults 1.5%; pin 2% so C Δ is vs the seed.
    "div_exit_thr": 0.02,
    "div_entry_thr": 0.02,
}

# Canonical 基线1m (=旧 1s 路径) daily CSVs for diagnose
DAILY_PATHS: dict[tuple[str, str], Path] = {
    ("A", "jan24"): FLOW / "F_flip05_sl10_oldpath_jan24_5star_s8_eq500_min100_A_oldpath_1s_jan24_daily.csv",
    ("A", "feb24"): FLOW / "F_flip05_sl10_oldpath_feb24_A_5star_s8_eq500_min100_A_oldpath_1s_feb24_daily.csv",
    ("A", "jun26"): FLOW / "F_flip05_sl10_oldpath_jun26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_jun26_daily.csv",
    ("A", "jul26"): FLOW / "F_flip05_sl10_oldpath_jul26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_jul26_daily.csv",
    ("A", "aug26"): FLOW / "F_flip05_sl10_oldpath_aug26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_aug26_daily.csv",
    ("C", "jan24"): FLOW / "F_flip05_sl10_oldpath_jan24_C_5star_s8_eq500_min100_C_oldpath_1s_jan24_daily.csv",
    ("C", "feb24"): FLOW / "F_flip05_sl10_oldpath_feb24_C_5star_s8_eq500_min100_C_oldpath_1s_feb24_daily.csv",
    ("C", "jun26"): FLOW / "F_flip05_sl10_oldpath_jun26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_jun26_daily.csv",
    ("C", "jul26"): FLOW / "F_flip05_sl10_oldpath_jul26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_jul26_daily.csv",
    ("C", "aug26"): FLOW / "F_flip05_sl10_oldpath_aug26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_aug26_daily.csv",
}
if TRACK == "ugl_dom":
    # Seed stack (fill script), not the promoted 1m live params.
    BASE_A["major_flat_min_btc"] = 0.01
    BASE_A["div_exit_thr"] = 0.02
    BASE_A["div_entry_thr"] = 0.02
    BASE_C["div_exit_thr"] = 0.02
    BASE_C["div_entry_thr"] = 0.02
    DAILY_PATHS = {
        (book, mon): FLOW
        / (
            "F_flip05_sl10_oldpath_ugl_dom_vs_1s_5m_1m_s8_eq500_min100_"
            f"{book}_oldpath_ugl_dom_{mon}_daily.csv"
        )
        for book in ("A", "C")
        for mon in MONTHS_DEFAULT
    }

_MONTH = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _win(lab: str) -> tuple[str, str, str]:
    mon, yy = lab[:3].lower(), int(lab[3:])
    y, m = 2000 + yy, _MONTH[mon]
    start = f"{y:04d}-{m:02d}-01"
    end = f"{y + 1:04d}-01-01" if m == 12 else f"{y:04d}-{m + 1:02d}-01"
    return lab, start, end


def _load_1m_refs() -> dict[tuple[str, str], float]:
    if TRACK == "ugl_dom":
        out: dict[tuple[str, str], float] = {}
        a = FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json"
        if a.exists():
            raw = json.loads(a.read_text(encoding="utf-8"))
            months = ((raw.get("a5g05_cs2_mfb10") or {}).get("ugl_dom") or {})
            for m, cell in months.items():
                if isinstance(cell, dict) and cell.get("eq") is not None:
                    out[("A", m)] = float(cell["eq"])
        c = FLOW / "F_OLDPATH_UGL_DOM_C_SEED.json"
        if c.exists():
            raw = json.loads(c.read_text(encoding="utf-8"))
            months = raw.get("t03_a7g15_ugl_dom") or {}
            for m, cell in months.items():
                if isinstance(cell, dict) and cell.get("eq") is not None:
                    out[("C", m)] = float(cell["eq"])
        return out
    out = {}
    a = FLOW / "F_OLDPATH_1M_A_SEED.json"
    if a.exists():
        raw = json.loads(a.read_text(encoding="utf-8"))
        months = ((raw.get("a5g05_cs2_mfb10") or {}).get("1m") or {})
        for m, cell in months.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                out[("A", m)] = float(cell["eq"])
    c = FLOW / "F_OLDPATH_1M_C_SEED.json"
    if c.exists():
        raw = json.loads(c.read_text(encoding="utf-8"))
        # 2026-09-30: C 唯一基线 = blag；旧 1m 仅附录
        months = raw.get("t03_a7g15_blag") or raw.get("t03_a7g15_1m") or {}
        for m, cell in months.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                out[("C", m)] = float(cell["eq"])
    return out


def _load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "rounds": {},
        "kept": {"A": {}, "C": {}},
        "tried": [],
        "kicked": [],
        "diags": {},
        "next_round": 1,
    }


def _save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _append_learn(md: str) -> None:
    block = "\n" + md.strip() + "\n"
    if LEARN.exists():
        cur = LEARN.read_text(encoding="utf-8")
        head = md.strip().split("\n")[0]
        if head in cur:
            return
        LEARN.write_text(
            cur.replace(
                "# F / board-crush 策略结论活页\n",
                "# F / board-crush 策略结论活页\n" + block + "\n",
                1,
            ),
            encoding="utf-8",
        )
    else:
        LEARN.write_text(block, encoding="utf-8")


def _verdict(results: list[dict], probe: str) -> dict:
    by_book: dict[str, list[dict]] = {"A": [], "C": []}
    for r in results:
        if r.get("error") or r.get("delta_vs_ref") is None:
            continue
        by_book.setdefault(str(r.get("book")), []).append(r)
    out: dict = {
        "probe": probe,
        "kind": TRACK,
        "books": {},
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    for book, rows in by_book.items():
        if not rows:
            out["books"][book] = {"action": "SKIP", "reason": "no rows", "sum_delta": 0.0}
            continue
        deltas = [float(r["delta_vs_ref"]) for r in rows]
        s = sum(deltas)
        worst = min(deltas)
        months = {r["label"]: r["delta_vs_ref"] for r in rows}
        if any(r.get("error") for r in results if r.get("book") == book):
            action, reason = "FAIL", "errors in book rows"
        elif worst < -100:
            action, reason = "KICK", f"sumΔ={s:+.1f} worst={worst:+.1f}"
        elif s > 5:
            action, reason = "KEEP", f"sumΔ={s:+.1f} worst={worst:+.1f}"
        elif s > -5:
            action, reason = "NOISE", f"sumΔ={s:+.1f} worst={worst:+.1f}"
        else:
            action, reason = "KICK", f"sumΔ={s:+.1f} worst={worst:+.1f}"
        out["books"][book] = {
            "action": action,
            "reason": reason,
            "sum_delta": round(s, 1),
            "worst_delta": round(worst, 1),
            "months": months,
            "n": len(rows),
        }
    return out


# ---------------------------------------------------------------------------
# Diagnose (daily CSV → mechanisms)
# ---------------------------------------------------------------------------

def _f(r: dict, k: str) -> float:
    try:
        return float(r.get(k) or 0)
    except Exception:
        return 0.0


def _diagnose_dailies(months: list[str]) -> dict:
    """Fast phase: classify loss days from baseline dailies."""
    books: dict[str, Any] = {}
    for book in ("A", "C"):
        loss_rows: list[dict] = []
        for mon in months:
            p = DAILY_PATHS.get((book, mon))
            if not p or not p.exists():
                continue
            with p.open(encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    pnl = _f(r, "当日盈亏")
                    if pnl >= -1.0:
                        continue
                    loss_rows.append(
                        {
                            "mon": mon,
                            "day": r.get("日期"),
                            "pnl": pnl,
                            "sl": int(_f(r, "当日止损")),
                            "trail": int(_f(r, "当日移动止损")),
                            "ent": int(_f(r, "当日开仓")),
                            "tp": int(_f(r, "当日止盈")),
                            "exits": int(_f(r, "当日平仓")),
                        }
                    )
        sl3 = [x for x in loss_rows if x["sl"] >= 3]
        sl2 = [x for x in loss_rows if x["sl"] == 2]
        sl0 = [x for x in loss_rows if x["sl"] == 0]
        sl1 = [x for x in loss_rows if x["sl"] == 1]
        high_ent_sl = [x for x in loss_rows if x["sl"] >= 2 and x["ent"] >= 8]
        worst = sorted(loss_rows, key=lambda x: x["pnl"])[:10]
        mech_scores = {
            "sl_cascade": round(sum(x["pnl"] for x in sl3) + 0.5 * sum(x["pnl"] for x in sl2), 1),
            "sl_bleed": round(sum(x["pnl"] for x in sl1), 1),
            "no_sl_bleed": round(sum(x["pnl"] for x in sl0), 1),  # overnight / major_flat / div
            "chase_sl": round(sum(x["pnl"] for x in high_ent_sl), 1),
        }
        # dominant = most negative score
        dominant = min(mech_scores.items(), key=lambda kv: kv[1])[0] if mech_scores else "unknown"
        books[book] = {
            "n_loss_days": len(loss_rows),
            "mech_scores": mech_scores,
            "dominant": dominant,
            "n_sl3": len(sl3),
            "n_sl0": len(sl0),
            "worst": worst,
            "note": _mech_note(dominant, mech_scores, book),
        }
    out = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "months": months,
        "books": books,
        "cross": _cross_priority(books),
    }
    DIAG_DIR.mkdir(parents=True, exist_ok=True)
    (DIAG_DIR / "latest_daily_diag.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return out


def _mech_note(dom: str, scores: dict, book: str) -> str:
    if dom == "sl_cascade":
        return (
            f"{book}: 亏日主峰=连环SL（sl≥2/3）。"
            + ("A 已有 consec_sl→试 dsl2_flat 或收紧 div 砍错向腿。" if book == "A"
               else "C 无 consec_sl→优先挂 consec_sl_cap=2/flat。")
        )
    if dom == "no_sl_bleed":
        return (
            f"{book}: 大量无SL亏日→更像隔夜平亏/major_flat/div_exit 洗仓，"
            "不是 trail 旋钮；优先 soft05kp / 抬 mfb / 放宽 div_exit_thr。"
        )
    if dom == "chase_sl":
        return f"{book}: 高开仓+多SL→错向追打；禁解锁 flip；试 divx 收紧或 slday 已有则看 dsl2。"
    if dom == "sl_bleed":
        return f"{book}: 单点 SL 渗血；看 keep_trades 侧向，可能 short/sl 假方向。"
    return f"{book}: {dom} scores={scores}"


def _cross_priority(books: dict) -> list[dict]:
    """Ordered mech targets across books (worst score first)."""
    items: list[dict] = []
    for book, info in books.items():
        for mech, sc in (info.get("mech_scores") or {}).items():
            if sc >= -20:  # ignore mild
                continue
            items.append({"book": book, "mech": mech, "score": sc})
    items.sort(key=lambda x: x["score"])
    return items


# ---------------------------------------------------------------------------
# Knife catalog (mechanism → structural overlay) — NO pure trail knobs
# ---------------------------------------------------------------------------

Knife = dict  # id, mech, books, overlay, hypothesis


def _knife_catalog() -> list[Knife]:
    """Static catalog; runner filters by tried + diag priority + per-book fit."""
    return [
        {
            "id": "soft05kp",
            "mech": "no_sl_bleed",
            "books": ["A", "C"],
            "overlay": {
                "major_flat_soft_thr_frac": 0.5,
                "major_flat_soft_keep_profit": True,
            },
            "hypothesis": "无SL亏里含 soft/major_flat 砍赢空→只平浮亏空",
        },
        {
            "id": "c_consec_sl",
            "mech": "sl_cascade",
            "books": ["C"],
            "overlay": {
                "consec_sl_cap": 2,
                "consec_sl_cool_h": 1.0,
                "consec_sl_flat": True,
            },
            "hypothesis": "C 连环SL主亏且无 consec_sl→对齐 A 的 cs2",
        },
        {
            "id": "dsl2_flat",
            "mech": "sl_cascade",
            "books": ["A", "C"],
            "overlay": {"daily_sl_cap": 2, "daily_sl_flat": True},
            "hypothesis": "同日第2次SL平剩余仓，治杀手日连环（非 post_red）",
        },
        {
            "id": "mfb15",
            "mech": "no_sl_bleed",
            "books": ["A", "C"],
            "overlay": {"major_flat_min_btc": 0.015},
            "hypothesis": "major_flat 过早洗空→抬 BTC 门槛少假平",
        },
        {
            "id": "div_thr03",
            "mech": "chase_sl",
            "books": ["A", "C"],
            "overlay": {
                "div_exit_thr": 0.03,
                "div_entry_thr": 0.03,
                "div_exit_keep_profit": True,
            },
            "hypothesis": "错向/脱钩腿砍晚→略放宽 thr 仍 keep_profit，早砍亏腿",
        },
        {
            "id": "div_thr015",
            "mech": "sl_bleed",
            "books": ["A", "C"],
            "overlay": {
                "div_exit_thr": 0.015,
                "div_entry_thr": 0.015,
                "div_exit_keep_profit": True,
            },
            "hypothesis": "单点SL渗血=脱钩扛太久→收紧 divx 早平错腿",
        },
        {
            "id": "soft03kp",
            "mech": "no_sl_bleed",
            "books": ["A", "C"],
            "overlay": {
                "major_flat_soft_thr_frac": 0.3,
                "major_flat_soft_keep_profit": True,
            },
            "hypothesis": "soft05 过猛时试 0.3×thr + keep_profit（分书）",
        },
        {
            "id": "mfb08",
            "mech": "sl_bleed",
            "books": ["A"],
            "overlay": {"major_flat_min_btc": 0.008},
            "hypothesis": "A 假方向空扛→略降 mfb 更早 major_flat（仅 A 试）",
        },
        {
            "id": "c_no_short_green",
            "mech": "chase_sl",
            "books": ["C"],
            "overlay": {"skip_short_while_majors_green": True},
            "hypothesis": (
                "C 默认空会在主流已绿、未达多阈时继续加空；"
                "这段不新开空，下跌仍开空，不平已有仓"
            ),
        },
        {
            "id": "c_thr006",
            "mech": "chase_sl",
            "books": ["C"],
            "overlay": {
                "day_flow_btc_thr": 0.006,
                "day_regime_red_thr": 0.006,
                "day_regime_recover_thr": 0.003,
            },
            "hypothesis": "C 侧向阈 0.3% 太容易翻多；收到 0.6% 再确认，少假多",
        },
        {
            "id": "c_flip_all_losers",
            "mech": "no_sl_bleed",
            "books": ["C"],
            "overlay": {"hedge_flip_flat_all_losers": True},
            "hypothesis": (
                "C 弱月（feb）无SL、仓没满所以翻面不平浮亏腿；"
                "侧向翻面时平掉全部浮亏反向腿，赢腿留下，不禁后续开仓"
            ),
        },
        {
            "id": "c_slday_check",
            "mech": "sl_cascade",
            "books": ["C"],
            "overlay": {"short_sl_board_cool_bj_day": True},
            "hypothesis": "确认 C 已开 slday；若基线已开则本刀应≈噪声（占位跳过）",
            "skip_if_base_has": True,  # C BASE already has slday
        },
    ]


def _propose_knives(diag: dict, st: dict) -> list[Knife]:
    tried = set(st.get("tried") or [])
    kept = st.get("kept") or {}
    kicked = set(st.get("kicked") or [])
    # soft05kp may already be in R1
    out: list[Knife] = []
    seen: set[str] = set()
    priority = list(diag.get("cross") or [])
    # ensure both books' dominant appear first
    for book, info in (diag.get("books") or {}).items():
        dom = info.get("dominant")
        if dom:
            priority.insert(0, {"book": book, "mech": dom, "score": (info.get("mech_scores") or {}).get(dom, 0)})
    # dedupe priority by (book,mech) keeping first
    seen_pm: set[tuple[str, str]] = set()
    ordered_mechs: list[tuple[str, str]] = []
    for p in priority:
        key = (str(p["book"]), str(p["mech"]))
        if key in seen_pm:
            continue
        seen_pm.add(key)
        ordered_mechs.append(key)

    catalog = _knife_catalog()
    for book, mech in ordered_mechs:
        for k in catalog:
            if k["id"] in tried or k["id"] in kicked or k["id"] in seen:
                continue
            if k.get("skip_if_base_has"):
                continue
            if mech != k["mech"] and k["mech"] not in {mech}:
                # also allow knife if mech matches any priority for its books
                if book not in k["books"]:
                    continue
                if k["mech"] != mech:
                    continue
            if book not in k["books"]:
                continue
            # skip if this overlay already KEPT for book
            if k["id"] in (kept.get(book) or {}):
                continue
            # specialize books to the diagnosed book when knife allows multi
            kk = dict(k)
            kk["books"] = [book] if book in k["books"] else list(k["books"])
            # For multi-book mechs that both need same knife, expand later
            out.append(kk)
            seen.add(k["id"])
            break

    # second pass: any unused knife matching remaining cross mechs (both books)
    for k in catalog:
        if k["id"] in tried or k["id"] in kicked or k["id"] in seen:
            continue
        if k.get("skip_if_base_has"):
            continue
        mechs_needed = {p["mech"] for p in (diag.get("cross") or [])}
        if k["mech"] not in mechs_needed and k["mech"] not in {
            (diag.get("books") or {}).get("A", {}).get("dominant"),
            (diag.get("books") or {}).get("C", {}).get("dominant"),
        }:
            continue
        out.append(k)
        seen.add(k["id"])

    return out


def _kept_overlays(st: dict, book: str) -> dict:
    ov: dict = {}
    for _pid, info in (st.get("kept") or {}).get(book, {}).items():
        if isinstance(info, dict) and isinstance(info.get("overlay"), dict):
            ov.update(info["overlay"])
    return ov


def _effective_base(book: str, st: dict) -> dict:
    base = dict(BASE_A if book == "A" else BASE_C)
    base.update(_kept_overlays(st, book))
    return base


# ---------------------------------------------------------------------------
# BT runners
# ---------------------------------------------------------------------------

def _init(keep_ms: int, last_ms: int) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=keep_ms - bt.DAY_MS,
        keep_to_ms=last_ms + bt.HOUR_MS,
        http_workers=2,
    )
    ib.drop_cache_daily = False
    _span_h = max(0, (int(last_ms) - int(keep_ms)) // max(1, int(bt.HOUR_MS)))
    if _span_h <= 40 * 24:
        try:
            ib.warm_1m_range(
                ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
                int(keep_ms) - bt.DAY_MS,
                int(last_ms) + bt.HOUR_MS,
            )
        except Exception as e:
            print(f"  [init] warm warn: {e}", flush=True)
    else:
        print(f"  [init] majors 1m warm skip span_h={_span_h}", flush=True)
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, refs=_load_1m_refs())


def _run_one(job: tuple) -> dict:
    tag, book, lab, ov, probe = job
    key = f"{tag}/{lab}"
    print(f"\n===== START {key} =====", flush=True)
    _lab, start, end = _win(lab)
    t0, t1 = _ms(start), _ms(end)
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t < t1]
    if not stamps:
        return {"key": key, "book": book, "label": lab, "error": "no stamps", "probe": probe}
    ib = _WORKER["intrabar"]
    soft = float(ov.get("day_flow_btc_thr") or 0.01)
    sl_v = 0.10
    daily = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    ov_clean = {
        k: v
        for k, v in (ov or {}).items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    bar_ms = int(ov_clean.get("majors_maps_bar_ms") or 60_000)
    majors_maps = {"BTC-USDT-SWAP": {}, "ETH-USDT-SWAP": {}, "SOL-USDT-SWAP": {}}
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,
        sl=sl_v,
        lever=float(LEVER),
        max_slots=8,
        max_hold_h=a6.MAX_HOLD_DISABLED_H,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=0.10,
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_loss_bj_open=True,
        div_exit_thr=0.015,
        div_entry_thr=0.015,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=majors_maps,
        majors_maps_bar_ms=bar_ms,
        daily_path=str(daily),
        daily_print_tag=key,
        keep_trades=os.environ.get("BT_KEEP_TRADES", "1") != "0",
    )
    kw.update(ov_clean)
    if "min_abs_ret" in kw:
        bt.GATES["min_abs_ret"] = float(kw.pop("min_abs_ret"))
    if "max_abs_ret" in kw:
        bt.GATES["max_abs_ret"] = float(kw.pop("max_abs_ret"))
    try:
        r = a6.simulate_6slot(**kw)
        if kw["keep_trades"]:
            days = {
                x.strip()
                for x in str(os.environ.get("BT_TRADE_DAYS") or "").split(",")
                if x.strip()
            }
            trades = []
            for t in r.get("trades") or []:
                if days and str(t.get("day") or "") not in days:
                    continue
                trades.append(t)
            tp = FLOW / f"F_trades_{tag}_{lab}.json"
            tp.write_text(
                json.dumps(trades, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"TRADES {tp} n={len(trades)}", flush=True)
        eq = float(r.get("equity_end") or 0.0)
        ref = (_WORKER.get("refs") or {}).get((book, lab))
        out = {
            "key": key,
            "book": book,
            "label": lab,
            "probe": probe,
            "equity_end": round(eq, 1),
            "ref_eq": ref,
            "delta_vs_ref": round(eq - float(ref), 1) if ref is not None else None,
            "n_major_flat_soft": int(r.get("n_major_flat_soft") or 0),
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_enter_dual_opp": int(r.get("n_enter_dual_opp") or 0),
            "entry_dual_opposite": bool(r.get("entry_dual_opposite") or False),
            "n_tp": int(r.get("n_tp") or 0),
            "n_sl": int(r.get("n_sl") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "n_trail_half": int(r.get("n_trail_half") or 0),
            "n_trail_rejoin": int(r.get("n_trail_rejoin") or 0),
            "n_dead_leg": int(r.get("n_dead_leg") or 0),
            "n_peak_stall": int(r.get("n_peak_stall") or 0),
            "n_mae_dom": int(r.get("n_mae_dom") or 0),
            "n_shallow_mae": int(r.get("n_shallow_mae") or 0),
            "n_soft_peak_mae": int(r.get("n_soft_peak_mae") or 0),
            "n_adverse_vel": int(r.get("n_adverse_vel") or 0),
            "n_grind_exit": int(r.get("n_grind_exit") or 0),
            "n_soft_grind": int(r.get("n_soft_grind") or 0),
            "n_shallow_stuck": int(r.get("n_shallow_stuck") or 0),
            "n_ct_shape": int(r.get("n_ct_shape") or 0),
            "n_vh_exit": int(r.get("n_vh_exit") or 0),
            "n_park2_exit": int(r.get("n_park2_exit") or 0),
            "n_park4_exit": int(r.get("n_park4_exit") or 0),
            "n_fade3_exit": int(r.get("n_fade3_exit") or 0),
            "n_act10_exit": int(r.get("n_act10_exit") or 0),
            "n_wif_exit": int(r.get("n_wif_exit") or 0),
            "n_aave_exit": int(r.get("n_aave_exit") or 0),
            "n_pnut_exit": int(r.get("n_pnut_exit") or 0),
            "n_fart_exit": int(r.get("n_fart_exit") or 0),
            "n_bera_exit": int(r.get("n_bera_exit") or 0),
            "n_cap_exit": int(r.get("n_cap_exit") or 0),
            "n_dood_exit": int(r.get("n_dood_exit") or 0),
            "n_plat_exit": int(r.get("n_plat_exit") or 0),
            "n_major_flat": int(r.get("n_major_flat") or 0),
            "n_skip_bj01_h1_h0div": int(r.get("n_skip_bj01_h1_h0div") or 0),
            "n_skip_bj01_thin": int(r.get("n_skip_bj01_thin") or 0),
            "n_bj01_thin_sized": int(r.get("n_bj01_thin_sized") or 0),
            "n_bug_bj01_thin": int(r.get("n_bug_bj01_thin") or 0),
            "n_bj01_sticky_use": int(r.get("n_bj01_sticky_use") or 0),
            "n_bj01_sticky_set": int(r.get("n_bj01_sticky_set") or 0),
            "n_bj01_sticky_clear": int(r.get("n_bj01_sticky_clear") or 0),
            "n_bj01_thin_skip_unrel": int(r.get("n_bj01_thin_skip_unrel") or 0),
            "n_skip_bj01_next_hour_cool": int(r.get("n_skip_bj01_next_hour_cool") or 0),
            "bj01_pick_log": list(r.get("bj01_pick_log") or []),
            "n_skip_prior_rally": int(r.get("n_skip_prior_rally") or 0),
            "n_skip_div_reentry": int(r.get("n_skip_div_reentry") or 0),
            "n_skip_prior1h_ext": int(r.get("n_skip_prior1h_ext") or 0),
            "n_skip_dd6": int(r.get("n_skip_dd6") or 0),
        }
        print(f"OK {key} eq={eq:.1f} Δ={out['delta_vs_ref']}", flush=True)
        return out
    except Exception as e:
        traceback.print_exc()
        return {"key": key, "book": book, "label": lab, "probe": probe, "error": str(e)}


def _run_round(
    *,
    round_id: str,
    probe: str,
    books: list[str],
    months: list[str],
    overlay_fn: Callable[[str], dict],
    st: dict,
) -> dict:
    refs = _load_1m_refs()
    jobs: list[tuple] = []
    for lab in months:
        for book in books:
            if (book, lab) not in refs:
                _log(f"skip {book}/{lab}: no 1m ref")
                continue
            base = _effective_base(book, st)
            ov = apply_spec_to_bt_kwargs(base, get_spec(TRACK))
            ov.update(overlay_fn(book))
            tag = f"{book}_{TRACK}_{probe}"
            jobs.append((tag, book, lab, ov, probe))
    if not jobs:
        return {"probe": probe, "books": {}, "error": "no jobs"}
    out_path = FLOW / f"F_overnight_{TRACK}_{round_id}_{probe}.json"
    verd_path = FLOW / f"F_overnight_{TRACK}_{round_id}_{probe}_verdict.json"
    wins = [_win(j[2]) for j in jobs]
    keep_ms = min(_ms(w[1]) for w in wins)
    last_ms = max(_ms(w[2]) for w in wins) - bt.HOUR_MS
    _log(f"{round_id} START {probe} jobs={len(jobs)} workers={WORKERS} books={books}")
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=_init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(_run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            if r.get("error"):
                _log(f"ERR {r.get('key')} {r.get('error')}")
            else:
                _log(f"OK {r.get('key')} eq={r.get('equity_end')} Δ={r.get('delta_vs_ref')}")
            out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    results.sort(key=lambda x: str(x.get("key") or ""))
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    vd = _verdict(results, probe)
    verd_path.write_text(json.dumps(vd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for book, info in (vd.get("books") or {}).items():
        _log(f"{round_id} {book}: {info.get('action')} — {info.get('reason')}")
    return vd


def _wait_external_r1(timeout_sec: int = 8 * 3600) -> dict | None:
    verd = FLOW / "F_probe_soft05kp_1m_verdict.json"
    out = FLOW / "F_probe_soft05kp_1m.json"
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        if verd.exists():
            try:
                vd = json.loads(verd.read_text(encoding="utf-8"))
                if vd.get("books"):
                    return vd
            except Exception:
                pass
        if out.exists():
            try:
                rows = json.loads(out.read_text(encoding="utf-8"))
                n_ok = sum(1 for r in rows if r.get("delta_vs_ref") is not None)
                n_err = sum(1 for r in rows if r.get("error"))
            except Exception:
                rows, n_ok, n_err = [], 0, 0
        else:
            rows, n_ok, n_err = [], 0, 0
        alive = False
        try:
            r = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                    "Where-Object { $_.CommandLine -match '_probe_soft05kp_1m' } | "
                    "Select-Object -First 1 -ExpandProperty ProcessId",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            alive = bool((r.stdout or "").strip())
        except Exception:
            alive = False
        if not alive and rows:
            vd = _verdict(rows, "soft05kp")
            verd.write_text(json.dumps(vd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _log(f"R1 external finished n_ok={n_ok} n_err={n_err}")
            return vd
        if not alive and not rows:
            _log("R1 external not running and no rows → in-loop")
            return None
        _log(f"waiting R1 soft05kp... alive={alive} rows={len(rows)} ok={n_ok}")
        time.sleep(90)
    return None


def _should_stop(st: dict, max_rounds: int, until_hour: int) -> str | None:
    n = int(st.get("next_round") or 1)
    if n > max_rounds:
        return f"max_rounds={max_rounds}"
    if until_hour > 0:
        h = datetime.now(BJ).hour
        if h >= until_hour and n > 2:
            return f"until_hour={until_hour} (now={h})"
    return None


def _apply_verdict(st: dict, round_id: str, knife: Knife, vd: dict, diag_note: str) -> None:
    st.setdefault("rounds", {})[round_id] = {
        "knife": knife["id"],
        "mech": knife["mech"],
        "hypothesis": knife["hypothesis"],
        "diag": diag_note,
        "verdict": vd,
    }
    st.setdefault("tried", [])
    if knife["id"] not in st["tried"]:
        st["tried"].append(knife["id"])
    for book, info in (vd.get("books") or {}).items():
        act = info.get("action")
        if act == "KEEP":
            st.setdefault("kept", {}).setdefault(book, {})[knife["id"]] = {
                **info,
                "overlay": knife["overlay"],
                "hypothesis": knife["hypothesis"],
                "mech": knife["mech"],
            }
        elif act == "KICK":
            if knife["id"] not in st.setdefault("kicked", []):
                st["kicked"].append(knife["id"])
    _save_state(st)
    lines = [
        f"## 2026-09-27 overnight {TRACK} {round_id} `{knife['id']}`（机制=`{knife['mech']}`）",
        "",
        f"- **假设**: {knife['hypothesis']}",
        f"- **诊断**: {diag_note}",
        f"- **刀**: `{json.dumps(knife['overlay'], ensure_ascii=False)}` books={knife['books']}",
    ]
    for b, i in (vd.get("books") or {}).items():
        lines.append(f"- **{b}**: `{i.get('action')}` — {i.get('reason')} months={i.get('months')}")
    lines.append("- 规则：KEEP 只挂受益书；禁止双书强行共用；禁止纯拧 trail。")
    _append_learn("\n".join(lines) + "\n")


def main() -> int:
    os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
    # 拉到的细 K 一律落盘；BT_INTRA_NO_PERSIST 已废（bt_intrabar 忽略）
    os.environ.pop("BT_INTRA_NO_PERSIST", None)
    months = [
        x.strip()
        for x in str(os.environ.get("BT_WINDOWS") or ",".join(MONTHS_DEFAULT)).split(",")
        if x.strip()
    ]
    max_rounds = max(1, int(os.environ.get("BT_MAX_ROUNDS") or 40))
    until_hour = int(os.environ.get("BT_UNTIL_HOUR") or 10)  # BJ; 0=off
    st = _load_state()
    _log(
        f"OVERNIGHT START track={TRACK} months={months} max_rounds={max_rounds} "
        f"until_hour={until_hour} workers={WORKERS} mode=diagnose→knife"
    )

    # ----- seed diagnose -----
    diag = _diagnose_dailies(months)
    for b, info in (diag.get("books") or {}).items():
        _log(f"DIAG {b}: dominant={info.get('dominant')} scores={info.get('mech_scores')} | {info.get('note')}")
    st["diags"]["seed"] = diag
    _save_state(st)
    _append_learn(
        f"## 2026-09-27 overnight 启诊（{TRACK} 五日线）\n\n"
        + "\n".join(
            f"- **{b}**: dominant=`{i.get('dominant')}` scores={i.get('mech_scores')} — {i.get('note')}"
            for b, i in (diag.get("books") or {}).items()
        )
        + "\n- 过夜改为：**先诊断亏因 → 机制刀**；禁止纯 trail_arm/gap 拧参。\n"
    )

    # ----- RN continuous: diagnose → next knife (R1 = first proposed) -----
    # soft05kp 在刀库里，仅当 no_sl_bleed 优先时才会被提出；不再硬插 R1。
    while True:
        stop = _should_stop(st, max_rounds, until_hour)
        if stop:
            _log(f"STOP {stop}")
            break
        n = int(st.get("next_round") or 1)
        round_id = f"R{n}"

        # refresh diag (still from baseline dailies; mechanism priority stable)
        diag = _diagnose_dailies(months)
        knives = _propose_knives(diag, st)
        if not knives:
            _log("no more mechanism knives in catalog → STOP")
            _append_learn(
                f"## 2026-09-27 overnight 刀库耗尽 @ {round_id}\n\n"
                "- 已试完机制目录；需人工下钻 keep_trades 再补刀（禁拧 trail）。\n"
                f"- kept={json.dumps(st.get('kept'), ensure_ascii=False)}\n"
            )
            break

        knife = knives[0]
        books = list(knife["books"])
        # If both A and C share mech and knife allows both, test both in one round
        cat = next((k for k in _knife_catalog() if k["id"] == knife["id"]), knife)
        if set(cat["books"]) >= {"A", "C"}:
            # include other book if same mech severe
            for b in ("A", "C"):
                if b in books:
                    continue
                info = (diag.get("books") or {}).get(b) or {}
                if info.get("dominant") == knife["mech"] or (
                    (info.get("mech_scores") or {}).get(knife["mech"], 0) < -80
                ):
                    books.append(b)
        knife = dict(knife)
        knife["books"] = books
        note = (
            f"priority={knife['mech']}; "
            + "; ".join(
                f"{b}:{(diag.get('books') or {}).get(b, {}).get('dominant')}"
                f"/{(diag.get('books') or {}).get(b, {}).get('mech_scores')}"
                for b in books
            )
        )
        _log(f"{round_id} KNIFE {knife['id']} mech={knife['mech']} books={books} | {knife['hypothesis']}")
        st["diags"][round_id] = {"knife": knife["id"], "note": note, "diag_books": diag.get("books")}
        _save_state(st)

        vd = _run_round(
            round_id=round_id,
            probe=str(knife["id"]),
            books=books,
            months=months,
            overlay_fn=lambda _b, ov=dict(knife["overlay"]): ov,
            st=st,
        )
        _apply_verdict(st, round_id, knife, vd, note)
        st["next_round"] = n + 1
        _save_state(st)

    _log(f"OVERNIGHT DONE kept={json.dumps(st.get('kept'), ensure_ascii=False)}")
    _save_state(st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
