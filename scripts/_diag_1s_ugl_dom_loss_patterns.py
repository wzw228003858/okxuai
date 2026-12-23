#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose shared 1s vs ugl_dom loss patterns on filled months.

Phase 1: daily CSV cluster (instant).
Phase 2: keep_trades for prioritized months (BT_DIAG_RUN=1).

  python scripts/_diag_1s_ugl_dom_loss_patterns.py
  BT_DIAG_RUN=1 BT_WORKERS=4 python scripts/_diag_1s_ugl_dom_loss_patterns.py
  BT_DIAG_RUN=1 BT_DIAG_JOBS=A_1s/jun26,A_ugl_dom/jul26 python scripts/_diag_1s_ugl_dom_loss_patterns.py
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
import traceback
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)
# Fine track (match filled runs)
os.environ.setdefault("BT_FINE_BAR", "1m")

FLOW = ROOT / "runs" / "bt_flows"
OUT_DIR = FLOW / "_diag_1s_ugl_dom"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0

# Canonical daily paths for filled months (prefer 1m fine-bar runs)
DAILIES: dict[tuple[str, str, str], Path] = {
    ("A", "1s", "jan24"): FLOW
    / "F_flip05_sl10_oldpath_jan24_5star_s8_eq500_min100_A_oldpath_1s_jan24_daily.csv",
    ("A", "1s", "feb24"): FLOW
    / "F_flip05_sl10_oldpath_feb24_A_5star_s8_eq500_min100_A_oldpath_1s_feb24_daily.csv",
    ("A", "1s", "jun26"): FLOW
    / "F_flip05_sl10_oldpath_jun26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_jun26_daily.csv",
    ("A", "1s", "jul26"): FLOW
    / "F_flip05_sl10_oldpath_jul26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_jul26_daily.csv",
    ("A", "1s", "aug26"): FLOW
    / "F_flip05_sl10_oldpath_aug26_AC_5star_1m_s8_eq500_min100_A_oldpath_1s_aug26_daily.csv",
    ("C", "1s", "jan24"): FLOW
    / "F_flip05_sl10_oldpath_jan24_C_5star_s8_eq500_min100_C_oldpath_1s_jan24_daily.csv",
    ("C", "1s", "feb24"): FLOW
    / "F_flip05_sl10_oldpath_feb24_C_5star_s8_eq500_min100_C_oldpath_1s_feb24_daily.csv",
    ("C", "1s", "jun26"): FLOW
    / "F_flip05_sl10_oldpath_jun26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_jun26_daily.csv",
    ("C", "1s", "jul26"): FLOW
    / "F_flip05_sl10_oldpath_jul26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_jul26_daily.csv",
    ("C", "1s", "aug26"): FLOW
    / "F_flip05_sl10_oldpath_aug26_AC_5star_1m_s8_eq500_min100_C_oldpath_1s_aug26_daily.csv",
}
for book in ("A", "C"):
    for mon in ("jan24", "feb24", "jun26", "jul26", "aug26"):
        DAILIES[(book, "ugl_dom", mon)] = (
            FLOW
            / f"F_flip05_sl10_oldpath_ugl_dom_vs_1s_5m_1m_s8_eq500_min100_{book}_oldpath_ugl_dom_{mon}_daily.csv"
        )

MONTH_EQ = {
    ("A", "1s"): {"jan24": 525, "feb24": 484, "jun26": 229, "jul26": 1094, "aug26": 433},
    ("A", "ugl_dom"): {
        "jan24": 470,
        "feb24": 613,
        "jun26": 263,
        "jul26": 183,
        "aug26": 310,
    },
    ("C", "1s"): {"jan24": 678, "feb24": 410, "jun26": 1111, "jul26": 584, "aug26": 380},
    ("C", "ugl_dom"): {
        "jan24": 235,
        "feb24": 210,
        "jun26": 408,
        "jul26": 322,
        "aug26": 651,
    },
}

# Priority keep_trades jobs (worst hurts first)
DEFAULT_JOBS = [
    "A_1s/jun26",
    "A_ugl_dom/jul26",
    "A_ugl_dom/jun26",
    "C_ugl_dom/jan24",
    "C_ugl_dom/feb24",
    "C_1s/feb24",
    "A_1s/aug26",
    "C_1s/aug26",
    "A_ugl_dom/aug26",
    "C_ugl_dom/jul26",
    "A_1s/feb24",
    "C_ugl_dom/jun26",
]

_WORKER: dict = {}


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _label_window(lab: str) -> tuple[str, str]:
    mon = lab[:3].lower()
    yy = int(lab[3:])
    year = 2000 + yy
    m = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }[mon]
    start = f"{year:04d}-{m:02d}-01"
    if m == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{m + 1:02d}-01"
    return start, end


def _read_daily(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            day = str(r.get("日期") or "").strip()
            if not day:
                continue
            rows.append(
                {
                    "day": day,
                    "eq": float(r.get("已实现权益") or 0),
                    "mtm": float(r.get("市值权益") or 0),
                    "pnl": float(r.get("当日盈亏") or 0),
                    "ret_pct": float(r.get("当日收益率%") or 0),
                    "dd": float(r.get("累计最大回撤%") or 0),
                    "ent": int(float(r.get("当日开仓") or 0)),
                    "tp": int(float(r.get("当日止盈") or 0)),
                    "trail": int(float(r.get("当日移动止损") or 0)),
                    "sl": int(float(r.get("当日止损") or 0)),
                    "timeout": int(float(r.get("当日超时平") or 0)),
                    "pos_eod": int(float(r.get("日终持仓") or 0)),
                    "flat": int(float(r.get("当日平仓") or 0)),
                }
            )
    return rows


def phase1_dailies() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_days: list[dict] = []
    for (book, kind, mon), path in sorted(DAILIES.items()):
        rows = _read_daily(path)
        if not rows:
            print(f"MISSING daily {book}/{kind}/{mon} → {path.name}")
            continue
        for r in rows:
            all_days.append({**r, "book": book, "kind": kind, "mon": mon})

    # Top loss days overall
    print("\n========== TOP LOSS DAYS (daily PnL) ==========")
    top = sorted(all_days, key=lambda x: x["pnl"])[:40]
    print(
        f"{'book':2} {'kind':7} {'mon':5} {'day':10} {'pnl':>8} {'ent':>4} {'sl':>3} {'trail':>5} {'eq':>8}"
    )
    for r in top:
        print(
            f"{r['book']:2} {r['kind']:7} {r['mon']:5} {r['day']:10} "
            f"{r['pnl']:+8.1f} {r['ent']:4d} {r['sl']:3d} {r['trail']:5d} {r['eq']:8.1f}"
        )

    # Per series month pnl + worst days
    print("\n========== PER SERIES: month eq + top-5 loss days ==========")
    series_summ = {}
    for book in ("A", "C"):
        for kind in ("1s", "ugl_dom"):
            for mon in ("jan24", "feb24", "jun26", "jul26", "aug26"):
                days = [d for d in all_days if d["book"] == book and d["kind"] == kind and d["mon"] == mon]
                if not days:
                    continue
                eq_end = MONTH_EQ.get((book, kind), {}).get(mon)
                worst = sorted(days, key=lambda x: x["pnl"])[:5]
                sl_days = sum(1 for d in days if d["sl"] >= 2)
                consec_sl = sum(1 for d in days if d["sl"] >= 3)
                zero_ent_loss = [d for d in days if d["ent"] == 0 and d["pnl"] < -5]
                print(
                    f"\n{book}/{kind}/{mon} eq≈{eq_end} days={len(days)} "
                    f"sl>=2days={sl_days} sl>=3={consec_sl} zero_ent_loss={len(zero_ent_loss)}"
                )
                for d in worst:
                    print(
                        f"  {d['day']} pnl={d['pnl']:+.1f} ent={d['ent']} "
                        f"sl={d['sl']} trail={d['trail']} flat={d['flat']} eq={d['eq']:.1f}"
                    )
                series_summ[f"{book}/{kind}/{mon}"] = {
                    "eq": eq_end,
                    "worst": [
                        {
                            "day": d["day"],
                            "pnl": round(d["pnl"], 2),
                            "ent": d["ent"],
                            "sl": d["sl"],
                            "trail": d["trail"],
                        }
                        for d in worst
                    ],
                    "sl_ge2_days": sl_days,
                    "sl_ge3_days": consec_sl,
                }

    # Cross: same calendar day 1s vs ugl_dom
    print("\n========== DAYS WHERE ugl_dom << 1s (delta pnl) ==========")
    print(
        f"{'book':2} {'day':10} {'1s_pnl':>8} {'dom_pnl':>8} {'delta':>8} "
        f"{'1s_ent':>6} {'dom_ent':>7} {'1s_sl':>5} {'dom_sl':>6}"
    )
    diverges = []
    for book in ("A", "C"):
        for mon in ("jan24", "feb24", "jun26", "jul26", "aug26"):
            d1 = {
                d["day"]: d
                for d in all_days
                if d["book"] == book and d["kind"] == "1s" and d["mon"] == mon
            }
            du = {
                d["day"]: d
                for d in all_days
                if d["book"] == book and d["kind"] == "ugl_dom" and d["mon"] == mon
            }
            for day in sorted(set(d1) & set(du)):
                a, b = d1[day], du[day]
                delta = b["pnl"] - a["pnl"]
                row = {
                    "book": book,
                    "mon": mon,
                    "day": day,
                    "pnl_1s": a["pnl"],
                    "pnl_dom": b["pnl"],
                    "delta": delta,
                    "ent_1s": a["ent"],
                    "ent_dom": b["ent"],
                    "sl_1s": a["sl"],
                    "sl_dom": b["sl"],
                    "trail_1s": a["trail"],
                    "trail_dom": b["trail"],
                    # Heuristic: ugl_dom opened while 1s quiet → dominate fired (or pre-thr diverge)
                    "dom_extra_ent": b["ent"] - a["ent"],
                    "likely_dom_fire": b["ent"] > a["ent"] + 1 and b["ent"] >= 3,
                    "likely_block_same": abs(b["ent"] - a["ent"]) <= 1
                    and abs(b["pnl"] - a["pnl"]) < 15,
                }
                diverges.append(row)
    worst_div = sorted(diverges, key=lambda x: x["delta"])[:30]
    for r in worst_div:
        print(
            f"{r['book']:2} {r['day']:10} {r['pnl_1s']:+8.1f} {r['pnl_dom']:+8.1f} "
            f"{r['delta']:+8.1f} {r['ent_1s']:6d} {r['ent_dom']:7d} "
            f"{r['sl_1s']:5d} {r['sl_dom']:6d}"
            + ("  DOM?" if r["likely_dom_fire"] else "")
        )

    # Shared loss days: both kinds lose big
    print("\n========== SHARED BIG LOSS DAYS (both kinds pnl<-30) ==========")
    shared = []
    for book in ("A", "C"):
        for mon in ("jan24", "feb24", "jun26", "jul26", "aug26"):
            d1 = {
                d["day"]: d
                for d in all_days
                if d["book"] == book and d["kind"] == "1s" and d["mon"] == mon
            }
            du = {
                d["day"]: d
                for d in all_days
                if d["book"] == book and d["kind"] == "ugl_dom" and d["mon"] == mon
            }
            for day in sorted(set(d1) & set(du)):
                a, b = d1[day], du[day]
                if a["pnl"] < -30 and b["pnl"] < -30:
                    shared.append(
                        {
                            "book": book,
                            "mon": mon,
                            "day": day,
                            "pnl_1s": a["pnl"],
                            "pnl_dom": b["pnl"],
                            "ent_1s": a["ent"],
                            "ent_dom": b["ent"],
                            "sl_1s": a["sl"],
                            "sl_dom": b["sl"],
                        }
                    )
    shared = sorted(shared, key=lambda x: min(x["pnl_1s"], x["pnl_dom"]))
    for r in shared[:25]:
        print(
            f"{r['book']:2} {r['mon']:5} {r['day']} "
            f"1s={r['pnl_1s']:+.1f}(ent{r['ent_1s']} sl{r['sl_1s']}) "
            f"dom={r['pnl_dom']:+.1f}(ent{r['ent_dom']} sl{r['sl_dom']})"
        )

    # Days 1s loses with high SL (shared short-bleed signature)
    print("\n========== 1s HIGH-SL LOSS DAYS (sl>=3 & pnl<-20) ==========")
    for r in sorted(
        [
            d
            for d in all_days
            if d["kind"] == "1s" and d["sl"] >= 3 and d["pnl"] < -20
        ],
        key=lambda x: x["pnl"],
    )[:20]:
        print(
            f"{r['book']} {r['mon']} {r['day']} pnl={r['pnl']:+.1f} "
            f"ent={r['ent']} sl={r['sl']} trail={r['trail']}"
        )

    # ugl_dom-only catastrophe: big delta negative + extra entries
    print("\n========== ugl_dom-ONLY HURTS (delta<-50 & extra_ent>=3) ==========")
    only = [r for r in diverges if r["delta"] < -50 and r["dom_extra_ent"] >= 3]
    only = sorted(only, key=lambda x: x["delta"])
    for r in only[:25]:
        print(
            f"{r['book']} {r['day']} delta={r['delta']:+.1f} "
            f"1s={r['pnl_1s']:+.1f}/e{r['ent_1s']} dom={r['pnl_dom']:+.1f}/e{r['ent_dom']} "
            f"sl {r['sl_1s']}→{r['sl_dom']}"
        )

    payload = {
        "top_loss_days": [
            {
                "book": r["book"],
                "kind": r["kind"],
                "mon": r["mon"],
                "day": r["day"],
                "pnl": round(r["pnl"], 2),
                "ent": r["ent"],
                "sl": r["sl"],
                "trail": r["trail"],
            }
            for r in top
        ],
        "series": series_summ,
        "worst_dom_vs_1s": worst_div,
        "shared_big_loss": shared[:40],
        "ugl_dom_only_hurts": only[:40],
    }
    out = OUT_DIR / "phase1_daily_cluster.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")
    return payload


def _build_kw(book: str, kind: str, maps, stamps, ib, stack: dict) -> dict:
    import retest_F_live_now as bt
    import retest_live_6slot_anytime as a6
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec

    soft_a = 0.01
    soft_c = 0.003
    if book == "A":
        base = {
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "day_flow_btc_thr": soft_a,
            "day_regime_red_thr": soft_a,
            "day_regime_recover_thr": 0.005,
            "day_regime_tight_block_entry": True,
            "flat_loss_bj_open": True,
            "majors_ref": "both",
            "day_green_trail_arm": 0.03,
            "day_green_trail_gap": 0.01,
            "major_up_thr_no_entry": True,
        }
        soft = soft_a
    else:
        base = {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": soft_c,
            "day_regime_red_thr": soft_c,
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
        }
        soft = soft_c

    ov = apply_spec_to_bt_kwargs(base, get_spec(kind))
    ov = {
        k: v
        for k, v in (ov or {}).items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    majors_maps = {
        "BTC-USDT-SWAP": {},
        "ETH-USDT-SWAP": {},
        "SOL-USDT-SWAP": {},
    }
    sl_v = 0.10
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,
        sl=sl_v,
        lever=float(bt.LEVER),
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
        skip_dd_6h=float(stack.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(bt.LEVER),
        allow_mid_refill=True,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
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
        majors_maps_bar_ms=1_000,
        keep_trades=True,
    )
    kw.update(ov)
    return kw


def _init_worker(keep_ms: int, last_ms: int, stack: dict) -> None:
    import retest_F_live_now as bt
    import retest_live_8slot_hold18_last1y as h18
    import retest_live_onboard_offboard as ob
    from bt_intrabar import IntraBarResolver

    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 20e6),
        min_abs_ret=0.05,
        max_abs_ret=0.0,
    )
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    try:
        ib.warm_1m_range(
            ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
            int(keep_ms) - bt.DAY_MS,
            int(last_ms) + bt.HOUR_MS,
        )
    except Exception as e:
        print(f"  [init] warm warn: {e}", flush=True)
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _analyze_trades(trades: list[dict], *, book: str, kind: str, mon: str) -> dict:
    by_reason: dict[str, list[float]] = defaultdict(list)
    by_side_reason: dict[str, list[float]] = defaultdict(list)
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        reason = str(t.get("reason") or "?")
        side = str(t.get("side") or "short")
        pnl = float(t.get("pnl") or 0)
        by_reason[reason].append(pnl)
        by_side_reason[f"{side}/{reason}"].append(pnl)
        day = str(t.get("day") or "")
        if not day and t.get("exit_ts"):
            day = datetime.fromtimestamp(int(t["exit_ts"]) / 1000, tz=BJ).strftime(
                "%Y-%m-%d"
            )
        # also entry day
        eday = day
        if t.get("entry_ts"):
            eday = datetime.fromtimestamp(int(t["entry_ts"]) / 1000, tz=BJ).strftime(
                "%Y-%m-%d"
            )
        by_day[eday].append(t)

    reason_rows = sorted(
        (
            {
                "k": k,
                "n": len(v),
                "sum": round(sum(v), 2),
                "wr": round(sum(1 for x in v if x > 0) / max(1, len(v)), 3),
                "avg": round(sum(v) / max(1, len(v)), 2),
            }
            for k, v in by_side_reason.items()
        ),
        key=lambda x: x["sum"],
    )

    # day pnl from exits
    day_pnl = {}
    day_long_pnl = {}
    day_short_pnl = {}
    day_sl_n = {}
    day_long_n = {}
    for day, ts in by_day.items():
        day_pnl[day] = round(sum(float(t.get("pnl") or 0) for t in ts), 2)
        day_long_pnl[day] = round(
            sum(float(t.get("pnl") or 0) for t in ts if str(t.get("side")) == "long"), 2
        )
        day_short_pnl[day] = round(
            sum(float(t.get("pnl") or 0) for t in ts if str(t.get("side")) != "long"), 2
        )
        day_sl_n[day] = sum(
            1
            for t in ts
            if "sl" in str(t.get("reason") or "").lower()
            or str(t.get("reason")) == "sl"
        )
        day_long_n[day] = sum(1 for t in ts if str(t.get("side")) == "long")

    worst_days = sorted(day_pnl.items(), key=lambda x: x[1])[:8]
    long_sum = sum(float(t.get("pnl") or 0) for t in trades if str(t.get("side")) == "long")
    short_sum = sum(
        float(t.get("pnl") or 0) for t in trades if str(t.get("side")) != "long"
    )

    # consec SL: days with >=3 SL exits
    high_sl_days = [
        {"day": d, "sl_n": day_sl_n[d], "pnl": day_pnl[d], "long_n": day_long_n[d]}
        for d in day_sl_n
        if day_sl_n[d] >= 3
    ]
    high_sl_days = sorted(high_sl_days, key=lambda x: x["pnl"])

    return {
        "book": book,
        "kind": kind,
        "mon": mon,
        "n_trades": len(trades),
        "long_pnl": round(long_sum, 2),
        "short_pnl": round(short_sum, 2),
        "n_long": sum(1 for t in trades if str(t.get("side")) == "long"),
        "n_short": sum(1 for t in trades if str(t.get("side")) != "long"),
        "by_side_reason": reason_rows,
        "worst_exit_days": [
            {
                "day": d,
                "pnl": p,
                "long_pnl": day_long_pnl.get(d, 0),
                "short_pnl": day_short_pnl.get(d, 0),
                "sl_n": day_sl_n.get(d, 0),
                "long_n": day_long_n.get(d, 0),
            }
            for d, p in worst_days
        ],
        "high_sl_days": high_sl_days[:12],
    }


def _job(item: str) -> dict:
    import retest_live_6slot_anytime as a6

    # item like A_1s/jun26 or A_ugl_dom/jul26
    left, mon = item.split("/")
    if left.startswith("A_"):
        book = "A"
        kind = left[2:]
    else:
        book = "C"
        kind = left[2:]
    start, end = _label_window(mon)
    t0 = _ms(start)
    last = _ms(end) - 3600_000
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    stack = _WORKER["stack"]
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{book}_{kind}/{mon}"
    print(f"\n===== START keep_trades {key} stamps={len(stamps)} =====", flush=True)
    if len(stamps) < 24:
        return {"key": key, "error": "too_few"}
    kw = _build_kw(book, kind, maps, stamps, ib, stack)
    try:
        r = a6.simulate_6slot(**kw)
        trades = list(r.get("trades") or [])
        eq = float(r.get("equity_end") or 0)
        analysis = _analyze_trades(trades, book=book, kind=kind, mon=mon)
        analysis["equity_end"] = eq
        analysis["n_enter"] = int(r.get("n_enter") or 0)
        analysis["n_enter_long"] = int(r.get("n_enter_long") or 0)
        analysis["n_enter_ugl"] = int(r.get("n_enter_ugl") or 0)
        analysis["n_skip_thr_no_entry"] = int(r.get("n_skip_thr_no_entry") or 0)
        analysis["n_sl_short"] = int(r.get("n_sl_short") or 0)
        analysis["n_trail"] = int(r.get("n_trail") or 0)
        # persist trades
        tp = OUT_DIR / f"trades_{book}_{kind}_{mon}.json"
        tp.write_text(json.dumps(trades, ensure_ascii=False), encoding="utf-8")
        analysis["trades_path"] = str(tp)
        print(
            f"[OK] {key} eq={eq:.1f} trades={len(trades)} "
            f"long_pnl={analysis['long_pnl']:+.1f} short_pnl={analysis['short_pnl']:+.1f} "
            f"n_ugl={analysis['n_enter_ugl']}",
            flush=True,
        )
        print("  side/reason (worst first):", flush=True)
        for row in analysis["by_side_reason"][:12]:
            print(
                f"    {row['k']:<28} n={row['n']:3d} sum={row['sum']:+8.1f} "
                f"wr={row['wr']:.0%} avg={row['avg']:+.1f}",
                flush=True,
            )
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        return analysis
    except Exception as e:
        traceback.print_exc()
        return {"key": key, "error": str(e)}


def phase2_keep_trades(jobs: list[str]) -> list[dict]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    import retest_F_live_now as bt

    rec = json.loads((ROOT / "runs/recommend_F_flip05_trail.json").read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)

    # span all months in jobs
    keeps = []
    lasts = []
    for j in jobs:
        mon = j.split("/")[1]
        s, e = _label_window(mon)
        keeps.append(_ms(s))
        lasts.append(_ms(e) - bt.HOUR_MS)
    keep_ms = min(keeps)
    last_ms = max(lasts)

    workers = int(os.environ.get("BT_WORKERS") or min(4, max(2, (os.cpu_count() or 8) - 2)))
    print(f"jobs={len(jobs)} workers={workers} span={keep_ms}->{last_ms}", flush=True)

    # Group by month to warm smaller panels — run all jobs sharing month together
    by_mon: dict[str, list[str]] = defaultdict(list)
    for j in jobs:
        by_mon[j.split("/")[1]].append(j)

    results = []
    for mon in sorted(by_mon.keys()):
        js = by_mon[mon]
        s, e = _label_window(mon)
        km, lm = _ms(s), _ms(e) - bt.HOUR_MS
        print(f"\n### month {mon} jobs={js}", flush=True)
        _init_worker(km, lm, stack)
        # sequential within month to avoid API thrash; parallel across kinds OK with 2
        w = min(workers, len(js))
        if w <= 1:
            for j in js:
                results.append(_job(j))
        else:
            # ProcessPool needs re-init — run sequential for reliability with 1s HTTP
            for j in js:
                results.append(_job(j))
        _WORKER.clear()
        gc.collect()

    out = OUT_DIR / "phase2_keep_trades_summary.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")
    return results


def phase3_compare(phase1: dict, phase2: list[dict]) -> None:
    """Print shared vs ugl_dom-only mechanisms from keep_trades."""
    print("\n========== PHASE3: SHARED vs ugl_dom-ONLY (from keep_trades) ==========")
    by_key = {}
    for r in phase2:
        if r.get("error"):
            continue
        by_key[f"{r['book']}_{r['kind']}/{r['mon']}"] = r

    # Pair 1s vs ugl_dom same book/mon
    for book in ("A", "C"):
        for mon in ("jan24", "feb24", "jun26", "jul26", "aug26"):
            a = by_key.get(f"{book}_1s/{mon}")
            b = by_key.get(f"{book}_ugl_dom/{mon}")
            if not a or not b:
                continue
            print(f"\n## {book}/{mon}")
            print(
                f"  1s     eq={a.get('equity_end')} long_pnl={a['long_pnl']:+.1f} "
                f"short_pnl={a['short_pnl']:+.1f} n_long={a['n_long']}"
            )
            print(
                f"  ugl_dom eq={b.get('equity_end')} long_pnl={b['long_pnl']:+.1f} "
                f"short_pnl={b['short_pnl']:+.1f} n_long={b['n_long']} "
                f"n_enter_ugl={b.get('n_enter_ugl')}"
            )
            # reason intersection: short/sl etc
            def reason_map(r):
                return {x["k"]: x for x in r["by_side_reason"]}

            ma, mb = reason_map(a), reason_map(b)
            # shared short bleed
            for k in sorted(set(ma) | set(mb)):
                if not k.startswith("short/"):
                    continue
                sa = ma.get(k, {}).get("sum", 0)
                sb = mb.get(k, {}).get("sum", 0)
                if sa < -20 or sb < -20:
                    print(f"  SHARED? {k}: 1s={sa:+.1f} dom={sb:+.1f}")
            # long-only on dom
            for k, v in mb.items():
                if k.startswith("long/") and v["sum"] < -20:
                    print(
                        f"  DOM-ONLY {k}: sum={v['sum']:+.1f} n={v['n']} "
                        f"(1s long={ma.get(k, {}).get('sum', 0):+.1f})"
                    )


def main() -> None:
    print("=== PHASE1 daily cluster ===", flush=True)
    p1 = phase1_dailies()
    run = os.environ.get("BT_DIAG_RUN", "").strip() in {"1", "true", "True"}
    if not run:
        print(
            "\n(skip keep_trades; set BT_DIAG_RUN=1 to re-sim with trades)\n"
            "Daily cluster alone already shows dominate-extra vs shared days.",
            flush=True,
        )
        return
    jobs_env = os.environ.get("BT_DIAG_JOBS", "").strip()
    if jobs_env:
        jobs = [x.strip() for x in jobs_env.split(",") if x.strip()]
    else:
        jobs = list(DEFAULT_JOBS)
    print(f"\n=== PHASE2 keep_trades jobs={jobs} ===", flush=True)
    p2 = phase2_keep_trades(jobs)
    phase3_compare(p1, p2)


if __name__ == "__main__":
    main()
