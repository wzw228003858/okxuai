#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 structural opt under precise cascade→1m (NO 5m). last1y compound.

Focus (from loss-day analysis): BTC+ETH both-up days ≈96% strategy losses.
Variants: trend long/short boards, require_top_n_all_abs, TP ladder/burst,
profit_lock, peak_dd, skip_major_up.

  BT_SKIP_UNIVERSE_SYNC=1
  BT_WORKERS=N  (default min(8, cpu-2))
  BT_ONLY=lab1,lab2
  BT_EQ0=500
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_struct_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# Structural variants (precise 1m). Base = live-like short-only.
VARIANTS: list[tuple[str, dict]] = [
    ("s0_base_short", {}),
    # Trend: bull→涨幅榜多, bear/range→跌幅榜空
    (
        "s1_trend_long_range_short",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_dual": "and",
        },
    ),
    (
        "s1b_trend_flipflat",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_dual": "and",
            "trend_flip_flat": True,
        },
    ),
    # Bull block shorts (no flip long) — avoid shorting up days
    (
        "s2_bull_block_short",
        {
            "trend_dir": True,
            "trend_bull_mode": "block",
            "trend_range_mode": "short",
            "trend_dual": "and",
        },
    ),
    # 冻榜凑不够 TopN 全过 gate → 不开
    ("s3_require_top5_all_abs", {"require_top_n_all_abs": True}),
    (
        "s3b_trend_plus_top5",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_dual": "and",
            "require_top_n_all_abs": True,
        },
    ),
    # TP ladder: 1st free, 2nd 1%, 3rd+ 1.5%
    ("s4_tp_ladder_01_015", {"tp_pullback_ladder": [0.0, 0.01, 0.015]}),
    ("s4b_tp_ladder_015_02", {"tp_pullback_ladder": [0.0, 0.015, 0.02]}),
    ("s4c_tp_ladder_01_02_03", {"tp_pullback_ladder": [0.0, 0.01, 0.02, 0.03]}),
    # Consecutive TP burst cool
    (
        "s5_tpburst2_30m",
        {"tp_burst_cap": 2, "tp_burst_win_sec": 3600.0, "tp_burst_cool_sec": 1800.0},
    ),
    (
        "s5b_tpburst3_1h",
        {"tp_burst_cap": 3, "tp_burst_win_sec": 3600.0, "tp_burst_cool_sec": 3600.0},
    ),
    # Profit lock / peak DD
    ("s6_plock10", {"profit_lock_frac": 0.10}),
    ("s6b_plock20", {"profit_lock_frac": 0.20}),
    ("s6c_peakdd15", {"peak_dd_frac": 0.15, "peak_dd_flat": False}),
    # Skip entries when majors up hard
    ("s7_skip_major_up2", {"skip_major_up": 0.02, "skip_major_mode": "both"}),
    ("s7b_skip_major_up1", {"skip_major_up": 0.01, "skip_major_mode": "btc"}),
    # Combos aimed at survival
    (
        "s8_trend_ladder_top5",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_dual": "and",
            "require_top_n_all_abs": True,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
        },
    ),
    (
        "s8b_trend_block_ladder_plock",
        {
            "trend_dir": True,
            "trend_bull_mode": "block",
            "trend_range_mode": "short",
            "trend_dual": "and",
            "require_top_n_all_abs": True,
            "tp_pullback_ladder": [0.0, 0.01, 0.015],
            "profit_lock_frac": 0.10,
            "tp_burst_cap": 3,
            "tp_burst_win_sec": 3600.0,
            "tp_burst_cool_sec": 1800.0,
        },
    ),
    (
        "s8c_trend_long_burst_melt12",
        {
            "trend_dir": True,
            "trend_bull_mode": "long",
            "trend_range_mode": "short",
            "trend_dual": "and",
            "daily_loss_frac": 0.12,
            "tp_burst_cap": 2,
            "tp_burst_win_sec": 1800.0,
            "tp_burst_cool_sec": 3600.0,
            "require_top_n_all_abs": True,
        },
    ),
    (
        "s9_short_worsen_top5",
        {"short_still_worsening": True, "require_top_n_all_abs": True},
    ),
]

_only = {x.strip() for x in (os.environ.get("BT_ONLY") or "").split(",") if x.strip()}
if _only:
    VARIANTS = [(a, b) for a, b in VARIANTS if a in _only]

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver  # noqa: WPS433

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["deny"] = set(deny_list)


def _run_one(label: str, ov: dict) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    deny = _WORKER["deny"]
    gc.collect()
    min_vol = float(ov.get("min_vol", 20e6))
    bt.GATES["min_vol"] = min_vol
    if "min_abs_ret" in ov:
        bt.GATES["min_abs_ret"] = float(ov["min_abs_ret"])
    else:
        bt.GATES["min_abs_ret"] = 0.05
    if "top_n" in ov:
        bt.TOP_N = int(ov["top_n"])
    else:
        bt.TOP_N = 5
    max_slots = int(ov.get("max_slots", 8))
    ladder = ov.get("tp_pullback_ladder")
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "max_slots": max_slots,
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": float(ov.get("sl_cool_h", 1.0)),
        "tp_reentry": str(ov.get("tp_reentry", "immediate")),
        "tp_cool_h": float(ov.get("tp_cool_h", 0.0)),
        "tp_pullback_pct": float(ov.get("tp_pullback_pct", 0.0)),
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "tp_burst_cap": int(ov.get("tp_burst_cap", 0) or 0),
        "tp_burst_win_sec": float(ov.get("tp_burst_win_sec", 0) or 0),
        "tp_burst_cool_sec": float(ov.get("tp_burst_cool_sec", 0) or 0),
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": int(ov.get("consec_sl_cap", 3)),
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "stop_at_min_eq": True,
        "stop_at_max_dd": float(os.environ.get("BT_STOP_MAX_DD") or 0.0),
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "trend_dir": bool(ov.get("trend_dir", False)),
        "trend_bull_mode": str(ov.get("trend_bull_mode", "long")),
        "trend_range_mode": str(ov.get("trend_range_mode", "mix")),
        "trend_dual": str(ov.get("trend_dual", "off")),
        "trend_flip_flat": bool(ov.get("trend_flip_flat", False)),
        "profit_lock_frac": float(ov.get("profit_lock_frac", 0) or 0),
        "peak_dd_frac": float(ov.get("peak_dd_frac", 0) or 0),
        "peak_dd_flat": bool(ov.get("peak_dd_flat", True)),
        "skip_major_up": float(ov.get("skip_major_up", 0) or 0),
        "skip_major_mode": str(ov.get("skip_major_mode", "both")),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()
    eq = float(r.get("equity_end") or 0)
    return {
        "label": label,
        "ov": ov,
        "equity_end": eq,
        "pnl": float(r.get("pnl") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "min_eq": float(r.get("min_eq") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_day_melt": int(r.get("n_day_melt") or 0),
        "n_profit_lock": int(r.get("n_profit_lock") or 0),
        "n_skip_profit_lock": int(r.get("n_skip_profit_lock") or 0),
        "n_skip_tp_reentry": int(r.get("n_skip_tp_reentry") or 0),
        "blew": bool(r.get("blew")),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "stopped_max_dd": bool(r.get("stopped_max_dd")),
        "stopped_max_dd_day": r.get("stopped_max_dd_day"),
        "n_intrabar": int(r.get("n_intrabar") or 0),
        "n_intrabar_fallback": int(r.get("n_intrabar_fallback") or 0),
        "range": r.get("range"),
        "win_exit_pct": r.get("win_exit_pct"),
    }


def _job(item: tuple[str, dict]) -> dict:
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True}


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    cpu = os.cpu_count() or 4
    workers = int(os.environ.get("BT_WORKERS") or min(8, max(1, cpu - 2)))
    print(
        f"STRUCT precise1m last1y | catalog={n} workers={workers} eq0={EQ0} deny={len(deny)} "
        f"cascade=1m | BT_INTRA_CASCADE={os.environ.get('BT_INTRA_CASCADE')}",
        flush=True,
    )
    print(f"window tip→-365d last_ms={last} t0={t0}", flush=True)

    rows: list[dict] = []
    prior_path = FLOW / "_F_sl10_struct_prior_dead.json"
    if prior_path.exists() and not _only:
        try:
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
            for r in prior.get("rows") or []:
                rows.append(r)
            print(f"merged prior dead rows={len(rows)} from {prior_path.name}", flush=True)
        except Exception as e:
            print(f"prior merge skip: {e}", flush=True)
    done_labs = {str(r.get("label")) for r in rows}
    run_variants = [(a, b) for a, b in VARIANTS if a not in done_labs]
    n = len(run_variants)
    workers = min(workers, max(1, n)) if n else 1
    if n == 0:
        print("nothing to run (all prior)", flush=True)
    else:
        print(
            f"run remaining jobs={n} workers={workers} (skipped prior={len(done_labs)}) "
            f"labels={[a for a,_ in run_variants]}",
            flush=True,
        )

    with ProcessPoolExecutor(
        max_workers=min(workers, max(1, n)) if n else 1,
        initializer=_init,
        initargs=(t0, last, list(deny)),
    ) as ex:
        if n:
            futs = {ex.submit(_job, item): item[0] for item in run_variants}
            done = 0
            for fut in as_completed(futs):
                done += 1
                lab = futs[fut]
                row = fut.result()
                rows.append(row)
                stop = row.get("stopped_max_dd_day") or row.get("stopped_min_eq_day")
                why = (
                    "dd80"
                    if row.get("stopped_max_dd")
                    else ("min_eq" if row.get("stopped_min_eq") else "-")
                )
                print(
                    f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                    f"stop={stop} ({why}) long={row.get('n_enter_long')} "
                    f"err={row.get('error')}",
                    flush=True,
                )

    def _score(r: dict) -> float:
        eq = float(r.get("equity_end") or 0)
        dd = float(r.get("dd") or 100)
        pen = 0.0
        if r.get("stopped_min_eq") or r.get("blew") or eq < EQ0:
            pen += 1e6
        # Prefer finished year + higher eq + lower dd
        stop_day = str(r.get("stopped_min_eq_day") or "")
        # later stop = better survival if both died
        surv = 0.0
        if stop_day and len(stop_day) >= 10:
            try:
                surv = float(stop_day[5:7]) * 30 + float(stop_day[8:10])
            except Exception:
                surv = 0.0
        return eq - 40.0 * dd + surv * 0.5 - pen

    ranked = sorted(rows, key=_score, reverse=True)
    base = next((r for r in rows if r.get("label") == "s0_base_short"), None)
    best = ranked[0] if ranked else None

    payload = {
        "tag": TAG,
        "parity": {
            "timing": "precise cascade→1m",
            "no_5m_truncate": True,
            "window": "last1y",
            "sizing": f"compound eq*0.95/n seed{EQ0:g}",
            "loss_day_note": "BTC+ETH both-up days were ~96% strategy-loss under base short",
        },
        "baseline": base,
        "best": best,
        "rows": rows,
        "ranked_labels": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        "precise cascade→1m | structural | last1y compound",
        "",
        f"{'label':<32} {'eq':>10} {'ret%':>9} {'dd%':>7} {'ent':>6} {'long':>5} {'stop':>12}",
        "-" * 88,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<32} "
            f"{float(r.get('equity_end') or 0):10.1f} "
            f"{float(r.get('ret_pct') or 0):9.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{int(r.get('n_enter_long') or 0):5d} "
            f"{str(r.get('stopped_max_dd_day') or r.get('stopped_min_eq_day') or ('blew' if r.get('blew') else '-')):>12}"
        )
    lines.append("")
    if best:
        lines.append(
            f"BEST {best.get('label')} eq={best.get('equity_end')} "
            f"dd={best.get('dd')} ov={best.get('ov')}"
        )
    if base:
        lines.append(
            f"BASE {base.get('label')} eq={base.get('equity_end')} "
            f"dd={base.get('dd')} stop={base.get('stopped_max_dd_day') or base.get('stopped_min_eq_day')}"
        )
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
