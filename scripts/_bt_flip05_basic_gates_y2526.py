#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""flip05：基本门控（取消 max_abs 30% + 6H回撤≥10%不开）× day_flow 变体，仅 y2526。

Basic gates (all variants):
  - max_abs_ret=0 (no upper |r| cap)
  - skip_dd_6h=0.10  (prior 6H high → open drawdown ≥10% → skip)

Variants (day_flow only; rest = recommend_F_flip05_trail):
  flip_long_up       日频基线同款（新门控）
  flip_sticky_band   BTC>+thr→多; BTC<-thr→空; 中间保持
  flip_day_and_hour  日涨且上小时绿→多; 否则空
  ma5_slope_side     BTC 4H MA5 粘性多空

Baseline对比：F_flip05_live_4y_eq500.json 的 y2526（旧门控，不重跑）。
min_eq=100；workers 默认 4。
"""
from __future__ import annotations

import gc
import json
import os
import sys
import traceback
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
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
WORKERS = int(os.environ.get("BT_WORKERS") or 4)
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
BASELINE = FLOW / "F_flip05_live_4y_eq500.json"
TAG = f"F_flip05_basic_v3_y2526_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

WINDOWS_ALL = [("y2526", "2025-09-01", "2026-09-01")]
WINDOWS = list(WINDOWS_ALL)

# (tag, day_flow_mode, thr, peak_dd_frac, peak_dd_flat, profit_lock_frac)
# Keep best side logics; add peak-DD / day profit-lock to cut giveback after Sep peaks.
VARIANTS_ALL = [
    ("fl15_pdd25", "flip_long_up", 0.015, 0.25, False, 0.0),
    ("fl15_pdd25flat", "flip_long_up", 0.015, 0.25, True, 0.0),
    ("fl15_plock40", "flip_long_up", 0.015, 0.0, False, 0.40),
    ("both_pdd25", "flip_both_majors", 0.005, 0.25, False, 0.0),
]
_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
VARIANTS = [v for v in VARIANTS_ALL if (not _ONLY_V or v[0] in _ONLY_V)]

_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def _load_stack() -> dict:
    rec = json.loads(REC_PATH.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    for k in (
        "day_flow_mode",
        "day_flow_btc_thr",
        "trail_arm",
        "trail_gap",
        "trail_cool_h",
        "board_rank_h",
        "daily_sl_cap",
        "major_reclaim_day_open",
        "flat_short_on_major_up",
        "major_up_sticky_day",
        "skip_major_up",
        "max_hold_h",
        "flat_all_bj_open",
        "entry_block_last_sec",
        "sl",
        "tp",
        "min_list_age_days",
        "board_displace_filter",
        "allow_mid_refill",
        "sl_cool_h",
        "consec_sl_cap",
        "consec_sl_cool_h",
        "consec_sl_flat",
        "daily_loss_frac",
        "daily_loss_cross_day",
        "max_slots",
        "lever",
        "skip_dd_6h",
    ):
        if k in rec and rec[k] is not None:
            stack[k] = rec[k]
    g = rec.get("gates") or {}
    if "board_displace_filter" in g:
        stack["board_displace_filter"] = bool(g["board_displace_filter"])
    if g.get("skip_dd_6h") is not None:
        stack["skip_dd_6h"] = float(g["skip_dd_6h"])
    if g.get("max_abs_ret") is not None:
        stack["max_abs_ret"] = float(g["max_abs_ret"])
    if g.get("min_vol") is not None:
        stack["min_vol"] = float(g["min_vol"])
    stack.setdefault("day_flow_mode", "flip_long_up")
    stack.setdefault("day_flow_btc_thr", 0.005)
    stack.setdefault("skip_dd_6h", 0.10)
    stack.setdefault("max_abs_ret", 0.0)
    stack.setdefault("min_vol", 10e6)
    stack.setdefault("trail_arm", 0.03)
    stack.setdefault("trail_gap", 0.005)
    stack.setdefault("trail_cool_h", 4.0)
    stack.setdefault("trail_sl_init", 0.0)
    stack.setdefault("board_rank_h", 6)
    stack.setdefault("sl", 0.10)
    stack.setdefault("tp", 0.0)
    stack.setdefault("max_slots", 8)
    stack.setdefault("max_hold_h", 18)
    stack.setdefault("min_list_age_days", 0.0)
    stack.setdefault("flat_all_bj_open", True)
    stack.setdefault("allow_mid_refill", True)
    stack.setdefault("entry_block_last_sec", 480)
    stack.setdefault("sl_cool_h", 1.0)
    stack.setdefault("consec_sl_cap", 3)
    stack.setdefault("consec_sl_cool_h", 12.0)
    stack.setdefault("consec_sl_flat", True)
    stack.setdefault("daily_loss_frac", 0.17)
    stack.setdefault("daily_loss_cross_day", False)
    stack.setdefault("daily_sl_cap", 1)
    stack.setdefault("major_reclaim_day_open", True)
    stack.setdefault("flat_short_on_major_up", True)
    stack.setdefault("major_up_sticky_day", True)
    stack.setdefault("skip_major_up", 0.015)
    stack.setdefault("board_displace_filter", True)
    return stack


def _init(keep_ms: int, last_ms: int, stack: dict) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 10e6),
        min_abs_ret=0.05,
        max_abs_ret=float(stack.get("max_abs_ret") if stack.get("max_abs_ret") is not None else 0.0),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = float(MIN_EQ)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _job(item: tuple) -> dict:
    vtag, mode, thr, peak_dd, peak_flat, plock, label, start_day, end_day = item
    base = _WORKER["stack"]
    stack = dict(base)
    stack["day_flow_mode"] = str(mode)
    stack["day_flow_btc_thr"] = float(thr)
    stack["peak_dd_frac"] = float(peak_dd)
    stack["peak_dd_flat"] = bool(peak_flat)
    stack["profit_lock_frac"] = float(plock)
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    t0 = _ms(start_day)
    t1_excl = _ms(end_day)
    last = t1_excl - bt.HOUR_MS
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{vtag}/{label}"
    if len(stamps) < 24:
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": f"too_few_hours n={len(stamps)}",
            "equity_end": 0.0,
        }
    gc.collect()
    sl = float(stack.get("sl", 0.10))
    tp = float(stack.get("tp", 0.0))
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    try:
        r = a6.simulate_6slot(
            maps,
            stamps,
            set(),
            cool=False,
            t0=int(stamps[0]),
            t1=int(stamps[-1]) + bt.HOUR_MS,
            tp=tp,
            sl=sl,
            lever=float(stack.get("lever") or LEVER),
            max_slots=int(stack.get("max_slots") or 8),
            max_hold_h=int(stack.get("max_hold_h") or 18),
            sl_cool_h=float(stack.get("sl_cool_h") or 1.0),
            tp_reentry="immediate",
            entry_window_sec=0,
            entry_block_last_sec=int(stack.get("entry_block_last_sec") or 480),
            intrabar=ib,
            eq0=EQ0,
            consec_sl_cap=int(stack.get("consec_sl_cap") or 3),
            consec_sl_cool_h=float(stack.get("consec_sl_cool_h") or 12.0),
            consec_sl_flat=bool(stack.get("consec_sl_flat", True)),
            daily_loss_frac=float(stack.get("daily_loss_frac") or 0.17),
            daily_loss_cross_day=bool(stack.get("daily_loss_cross_day", False)),
            daily_loss_on_trigger="block",
            daily_sl_cap=int(stack.get("daily_sl_cap") or 1),
            skip_major_up=float(stack.get("skip_major_up") or 0),
            skip_major_mode="btc",
            major_up_ref="day_open",
            flat_short_on_major_up=bool(stack.get("flat_short_on_major_up", True)),
            major_up_sticky_day=bool(stack.get("major_up_sticky_day", True)),
            major_reclaim_day_open=bool(stack.get("major_reclaim_day_open", True)),
            major_up_flip_long=bool(stack.get("major_up_flip_long", False)),
            board_rank_h=int(stack.get("board_rank_h") or 6),
            day_flow_mode=str(stack.get("day_flow_mode") or "flip_long_up"),
            day_flow_btc_thr=float(stack.get("day_flow_btc_thr") or 0.0),
            trail_arm=float(stack.get("trail_arm") or 0.03),
            trail_gap=float(stack.get("trail_gap") or 0.005),
            trail_sl_init=float(stack.get("trail_sl_init") or 0.0),
            trail_cool_h=float(stack.get("trail_cool_h") or 4.0),
            board_displace_filter=bool(stack.get("board_displace_filter", True)),
            skip_dd_6h=float(stack.get("skip_dd_6h") or 0.0),
            peak_dd_frac=float(stack.get("peak_dd_frac") or 0.0),
            peak_dd_flat=bool(stack.get("peak_dd_flat", True)),
            profit_lock_frac=float(stack.get("profit_lock_frac") or 0.0),
            min_list_age_days=float(stack.get("min_list_age_days") or 0.0),
            stop_at_min_eq=True,
            stop_at_max_dd=0.0,
            eod_flat=True,
            exit_slip=float(a6.SLIP),
            sl_book_margin=float(sl) * float(LEVER),
            allow_mid_refill=bool(stack.get("allow_mid_refill", True)),
            flat_all_bj_open=bool(stack.get("flat_all_bj_open", True)),
            daily_path=daily_path,
            daily_print_tag=str(vtag),
            keep_trades=False,
        )
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        n_tp = int(r.get("n_tp") or 0)
        n_sl = int(r.get("n_sl") or 0)
        n_trail = int(r.get("n_trail") or 0)
        n_win = n_tp + n_trail
        wr = (n_win / (n_win + n_sl) * 100.0) if (n_win + n_sl) else 0.0
        eq = float(r.get("equity_end") or 0)
        return {
            "key": key,
            "variant": vtag,
            "day_flow_mode": mode,
            "day_flow_btc_thr": thr,
            "label": label,
            "start": start_day,
            "end": end_day,
            "n_hours": len(stamps),
            "equity_end": eq,
            "pnl": round(eq - EQ0, 2),
            "pnl_pct": round((eq / EQ0 - 1.0) * 100.0, 2) if EQ0 else None,
            "dd": float(r.get("dd") or 0),
            "n_enter": int(r.get("n_enter") or 0),
            "n_tp": n_tp,
            "n_sl": n_sl,
            "n_trail": n_trail,
            "wr": round(wr, 1),
            "n_skip_dd6": r.get("n_skip_dd6"),
            "peak_dd_frac": float(peak_dd),
            "peak_dd_flat": bool(peak_flat),
            "profit_lock_frac": float(plock),
            "n_peak_dd": r.get("n_peak_dd"),
            "n_skip_peak_dd": r.get("n_skip_peak_dd"),
            "n_profit_lock": r.get("n_profit_lock"),
            "stopped_min_eq_day": r.get("stopped_min_eq_day"),
            "n_intrabar": r.get("n_intrabar"),
            "n_intrabar_fallback": r.get("n_intrabar_fallback"),
            "daily_csv": str(daily_path),
            "error": None,
        }
    except Exception as e:
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "equity_end": 0.0,
            "error": (str(e) or type(e).__name__) + " | " + traceback.format_exc(limit=6),
        }


def _load_baseline_y2526() -> dict:
    if not BASELINE.exists():
        return {}
    try:
        prev = json.loads(BASELINE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    for r in prev.get("windows") or []:
        if str(r.get("label")) == "y2526":
            return r
    return {}


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    if not VARIANTS:
        _log("ABORT: empty VARIANTS")
        return 2
    stack = _load_stack()
    keep_ms = min(_ms(w[1]) for w in WINDOWS)
    last_ms = max(_ms(w[2]) for w in WINDOWS) - bt.HOUR_MS
    jobs = [
        (vtag, mode, thr, pdd, pflat, plock, lab, s, e)
        for vtag, mode, thr, pdd, pflat, plock in VARIANTS
        for lab, s, e in WINDOWS
    ]
    workers = max(1, min(WORKERS, len(jobs)))
    base_row = _load_baseline_y2526()
    _log(
        f"START {TAG} jobs={len(jobs)} workers={workers} "
        f"eq0={EQ0} min_eq={MIN_EQ} min_vol={stack.get('min_vol', bt.GATES.get('min_vol'))} "
        f"max_abs={stack.get('max_abs_ret')} "
        f"skip_dd_6h={stack.get('skip_dd_6h')} variants={[v[0] for v in VARIANTS]}"
    )
    parity = {
        "aligned": [
            "basic: min_vol=10M; max_abs=off; skip_dd_6h=10% (long from high / short from low)",
            "v3 focus: peak-DD / day profit-lock on best side logics (cut post-peak giveback)",
            "trail arm3%/gap0.5% hardSL10%; board_rank_h=6; compound eq*0.95/8",
            "precise intrabar→1m HTTP fetch when missing",
            f"stop_at_min_eq mtm<{int(MIN_EQ)}; stop_at_max_dd=off",
        ],
        "gaps": [
            "baseline y2526 = old F_flip05_live_4y_eq500 (20M vol, max_abs=30%, no skip_dd6) — not re-run",
        ],
        "variants": [
            {
                "tag": t,
                "mode": m,
                "thr": thr,
                "peak_dd": pdd,
                "peak_dd_flat": pf,
                "profit_lock": pl,
            }
            for t, m, thr, pdd, pf, pl in VARIANTS
        ],
        "stack": stack,
    }
    rows: list[dict] = []
    t0 = datetime.now()
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(keep_ms, last_ms, stack),
    ) as ex:
        futs = {ex.submit(_job, j): j[0] for j in jobs}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"key": lab, "equity_end": 0.0, "error": str(e)}
            rows.append(r)
            _log(
                f"  [{len(rows)}/{len(jobs)}] {r.get('key')}: eq={r.get('equity_end')} "
                f"dd={r.get('dd')} ent={r.get('n_enter')} skip_dd6={r.get('n_skip_dd6')} "
                f"stop={r.get('stopped_min_eq_day')} err={r.get('error')}"
            )
    order = {v[0]: i for i, v in enumerate(VARIANTS_ALL)}
    rows.sort(key=lambda x: order.get(str(x.get("variant")), 99))
    wall = (datetime.now() - t0).total_seconds()
    payload = {
        "tag": TAG,
        "eq0": EQ0,
        "min_eq": MIN_EQ,
        "workers": workers,
        "wall_sec": round(wall, 1),
        "parity": parity,
        "baseline_y2526": base_row,
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    bp = float(base_row.get("pnl_pct") or 0) if base_row else None
    lines = [
        f"=== {TAG} ===",
        f"basic: max_abs=off skip_dd_6h=10%  min_eq={MIN_EQ} workers={workers} wall={wall:.0f}s",
        f"baseline y2526 (old gates): eq={base_row.get('equity_end')} pnl%={base_row.get('pnl_pct')} "
        f"stop={base_row.get('stopped_min_eq_day')}",
        "",
        f"{'variant':<20} {'eq':>10} {'pnl%':>9} {'Δpnl%':>9} {'dd':>6} {'ent':>6} "
        f"{'skip6':>6} {'wr':>6} {'stop':<12}",
    ]
    for r in rows:
        vp = float(r.get("pnl_pct") or 0)
        dlt = (vp - bp) if bp is not None else None
        lines.append(
            f"{str(r.get('variant')):<20} "
            f"{float(r.get('equity_end') or 0):10.1f} "
            f"{vp:9.1f} "
            f"{(dlt if dlt is not None else 0):+9.1f} "
            f"{float(r.get('dd') or 0):6.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{int(r.get('n_skip_dd6') or 0):6d} "
            f"{float(r.get('wr') or 0):6.1f} "
            f"{str(r.get('stopped_min_eq_day') or '-'):<12}"
            + (f" ERR {r.get('error')}" if r.get("error") else "")
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"wrote {OUT}")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
