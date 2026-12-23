#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""flip05 trail：hour 多空判向变体 × 四个 9月→次年9月窗。

基线不重跑：对比 runs/bt_flows/F_flip05_live_4y_eq500.json
  (day_flow=flip_long_up thr=0.5% 日频 BTC)

变体（只改 day_flow_mode / thr，其余 stack 同 recommend_F_flip05_trail）：
  hour_board_count       本小时可开多(涨幅榜)数 vs 可开空(跌幅榜)数；多>空→多；空>多→空；平→翻上小时
  hour_board_count_keep  同上，平局保持上小时方向
  hour_btc_ret           上小时 BTC close/open−1 > thr → 多，否则空（thr=0.005）
  hour_btc_ret0          同上 thr=0（绿→多，红/平→空）
  hour_red_losers        hour_red_short_or_green_long_losers（已有：红空/绿多，多走跌幅榜）

Compound eq*0.95/8 seed500. Full universe. Precise 1m cascade HTTP.
Workers default 4 (BT_WORKERS). jobs = variants × windows.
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
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "50"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 50)
WORKERS = int(os.environ.get("BT_WORKERS") or 4)
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
BASELINE = FLOW / "F_flip05_live_4y_eq500.json"
TAG = f"F_flip05_hour_side_4y_eq{int(EQ0)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

WINDOWS_ALL = [
    ("y2223", "2022-09-01", "2023-09-01"),
    ("y2324", "2023-09-01", "2024-09-01"),
    ("y2425", "2024-09-01", "2025-09-01"),
    ("y2526", "2025-09-01", "2026-09-01"),
]
_ONLY_W = {x.strip() for x in str(os.environ.get("BT_ONLY") or "").split(",") if x.strip()}
WINDOWS = [w for w in WINDOWS_ALL if (not _ONLY_W or w[0] in _ONLY_W)]

# (variant_tag, day_flow_mode, day_flow_btc_thr)
VARIANTS_ALL = [
    ("hour_board_count", "hour_board_count", 0.005),
    ("hour_board_count_keep", "hour_board_count_keep", 0.005),
    ("hour_btc_ret", "hour_btc_ret", 0.005),
    ("hour_btc_ret0", "hour_btc_ret", 0.0),
    ("hour_red_losers", "hour_red_short_or_green_long_losers", 0.005),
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
    ):
        if k in rec and rec[k] is not None:
            stack[k] = rec[k]
    g = rec.get("gates") or {}
    if "board_displace_filter" in g:
        stack["board_displace_filter"] = bool(g["board_displace_filter"])
    stack.setdefault("day_flow_mode", "flip_long_up")
    stack.setdefault("day_flow_btc_thr", 0.005)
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
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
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
    vtag, mode, thr, label, start_day, end_day = item
    base = _WORKER["stack"]
    stack = dict(base)
    stack["day_flow_mode"] = str(mode)
    stack["day_flow_btc_thr"] = float(thr)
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
            "day_flow_mode": mode,
            "day_flow_btc_thr": thr,
            "label": label,
            "start": start_day,
            "end": end_day,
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
            min_list_age_days=float(stack.get("min_list_age_days") or 0.0),
            stop_at_min_eq=True,
            stop_at_max_dd=0.0,
            eod_flat=True,
            exit_slip=float(a6.SLIP),
            sl_book_margin=float(sl) * float(LEVER),
            allow_mid_refill=bool(stack.get("allow_mid_refill", True)),
            flat_all_bj_open=bool(stack.get("flat_all_bj_open", True)),
            daily_path=daily_path,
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
            "day_flow_mode": mode,
            "day_flow_btc_thr": thr,
            "label": label,
            "start": start_day,
            "end": end_day,
            "equity_end": 0.0,
            "error": (str(e) or type(e).__name__) + " | " + traceback.format_exc(limit=6),
        }


def _load_baseline() -> dict[str, dict]:
    if not BASELINE.exists():
        return {}
    try:
        prev = json.loads(BASELINE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for r in prev.get("windows") or []:
        lab = str(r.get("label") or "")
        if lab:
            out[lab] = r
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    if not WINDOWS or not VARIANTS:
        _log("ABORT: empty WINDOWS or VARIANTS")
        return 2
    stack = _load_stack()
    keep_ms = min(_ms(w[1]) for w in WINDOWS)
    last_ms = max(_ms(w[2]) for w in WINDOWS) - bt.HOUR_MS
    jobs = [
        (vtag, mode, thr, lab, s, e)
        for vtag, mode, thr in VARIANTS
        for lab, s, e in WINDOWS
    ]
    workers = max(1, min(WORKERS, len(jobs)))
    baseline = _load_baseline()
    _log(
        f"START {TAG} jobs={len(jobs)} workers={workers} "
        f"eq0={EQ0} min_eq={MIN_EQ} variants={[v[0] for v in VARIANTS]} "
        f"wins={[w[0] for w in WINDOWS]} baseline={BASELINE.name if baseline else 'MISSING'}"
    )
    parity = {
        "aligned": [
            "same flip05 trail stack except day_flow_mode/thr override",
            "trail arm3%/gap0.5% hardSL10% tp=0",
            "1H freeze board_rank_h=6 + quote-vol Top250→gate",
            "compound eq*0.95/8 seed500",
            f"stop_at_min_eq mtm<{int(MIN_EQ)}; stop_at_max_dd=off",
            "precise intrabar→1m; missing fine HTTP-fetch",
        ],
        "gaps": [
            "hour_board_count uses same pick_targets gates as entries (displace/vol/abs_ret)",
            "baseline = prior F_flip05_live_4y_eq500 (not re-run)",
            "no historical per-hour liquidity Top250 tape",
        ],
        "recommend": str(REC_PATH),
        "baseline": str(BASELINE),
        "variants": [
            {"tag": t, "mode": m, "thr": thr} for t, m, thr in VARIANTS
        ],
        "stack_base": stack,
    }
    rows: list[dict] = []
    t_wall0 = datetime.now()
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(keep_ms, last_ms, stack),
    ) as ex:
        futs = {ex.submit(_job, j): j[0] + "/" + j[3] for j in jobs}
        for fut in as_completed(futs):
            key = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"key": key, "equity_end": 0.0, "error": str(e)}
            rows.append(r)
            _log(
                f"  [{len(rows)}/{len(jobs)}] {r.get('key')}: "
                f"eq={r.get('equity_end')} dd={r.get('dd')} "
                f"ent={r.get('n_enter')} trail={r.get('n_trail')} sl={r.get('n_sl')} "
                f"err={r.get('error')}"
            )
    v_order = {v[0]: i for i, v in enumerate(VARIANTS_ALL)}
    w_order = {w[0]: i for i, w in enumerate(WINDOWS_ALL)}
    rows.sort(
        key=lambda x: (
            v_order.get(str(x.get("variant")), 99),
            w_order.get(str(x.get("label")), 99),
        )
    )
    wall = (datetime.now() - t_wall0).total_seconds()
    payload = {
        "tag": TAG,
        "eq0": EQ0,
        "min_eq": MIN_EQ,
        "workers": workers,
        "wall_sec": round(wall, 1),
        "parity": parity,
        "baseline_file": str(BASELINE),
        "baseline_windows": baseline,
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"eq0={EQ0} min_eq={MIN_EQ} compound workers={workers} wall={wall:.0f}s jobs={len(jobs)}",
        f"baseline={BASELINE.name} (flip_long_up thr=0.5% day BTC) — not re-run",
        "",
        "--- baseline ---",
        f"{'win':<8} {'eq':>10} {'pnl%':>9} {'dd':>6} {'ent':>6} {'stop':<12}",
    ]
    for lab, _, _ in WINDOWS_ALL:
        b = baseline.get(lab) or {}
        if not b:
            lines.append(f"{lab:<8} {'—':>10}")
            continue
        lines.append(
            f"{lab:<8} {float(b.get('equity_end') or 0):10.1f} "
            f"{float(b.get('pnl_pct') or 0):9.1f} "
            f"{float(b.get('dd') or 0):6.1f} "
            f"{int(b.get('n_enter') or 0):6d} "
            f"{str(b.get('stopped_min_eq_day') or '-'):<12}"
        )
    lines.append("")
    lines.append("--- variants vs baseline (Δpnl% = var − base) ---")
    lines.append(
        f"{'variant':<22} {'win':<8} {'eq':>10} {'pnl%':>9} {'Δpnl%':>9} "
        f"{'dd':>6} {'ent':>6} {'wr':>6} {'stop':<12}"
    )
    by = {(str(r.get("variant")), str(r.get("label"))): r for r in rows}
    for vtag, _, _ in VARIANTS:
        for lab, _, _ in WINDOWS:
            r = by.get((vtag, lab)) or {}
            b = baseline.get(lab) or {}
            bp = float(b.get("pnl_pct") or 0) if b else None
            vp = float(r.get("pnl_pct") or 0) if r else None
            dlt = (vp - bp) if (bp is not None and vp is not None) else None
            lines.append(
                f"{vtag:<22} {lab:<8} "
                f"{float(r.get('equity_end') or 0):10.1f} "
                f"{float(r.get('pnl_pct') or 0):9.1f} "
                f"{(dlt if dlt is not None else 0):+9.1f} "
                f"{float(r.get('dd') or 0):6.1f} "
                f"{int(r.get('n_enter') or 0):6d} "
                f"{float(r.get('wr') or 0):6.1f} "
                f"{str(r.get('stopped_min_eq_day') or '-'):<12}"
                + (f" ERR {r.get('error')}" if r.get("error") else "")
            )
        lines.append("")
    lines.append("parity aligned: " + "; ".join(parity["aligned"][:3]) + " …")
    lines.append("parity gaps: " + "; ".join(parity["gaps"]))
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"wrote {OUT}")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
