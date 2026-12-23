#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Decompose :00-:03 entry_block_first gap: price drift vs missed hour-open vs path.

Runs paired sim (keep_trades) + hour-open price anatomy on local 1H/1m cache.
Default: Jun 2026 (largest gap month in blockfirst3m grid).
"""
from __future__ import annotations

import gc
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
MAX_SLOTS = 8
BLOCK_MS = 180_000
POLL_MS = 30_000
ENTRY_SLIP = 0.0003  # match retest_live_6slot_anytime default thin slip approx
OUT = ROOT / "runs" / "bt_flows" / "F_sl10_blockfirst3m_cause_analysis.json"
TXT = ROOT / "runs" / "bt_flows" / "F_sl10_blockfirst3m_cause_analysis.txt"


def month_bounds(y: int, m: int) -> tuple[int, int]:
    t0 = datetime(y, m, 1, 0, 0, tzinfo=BJ)
    if m == 12:
        t1 = datetime(y + 1, 1, 1, 0, 0, tzinfo=BJ)
    else:
        t1 = datetime(y, m + 1, 1, 0, 0, tzinfo=BJ)
    return int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)


def sim_kw(maps, stamps, ib, block_first_sec: int) -> dict:
    return a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_first_sec=int(block_first_sec),
        entry_block_last_sec=0,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
    )


def hour_key(ts: int) -> int:
    return (int(ts) // bt.HOUR_MS) * bt.HOUR_MS


def entry_offset_sec(entry_ts: int, hk: int) -> float:
    return (int(entry_ts) - int(hk)) / 1000.0


def slip_px(px: float, *, short: bool = True) -> float:
    if px <= 0:
        return px
    if short:
        return px * (1.0 - ENTRY_SLIP)
    return px * (1.0 + ENTRY_SLIP)


def board_picks(maps, vol_idx, hour_ts: int, top_n: int = 5) -> list[tuple[str, float, float]]:
    """Raw gated TopN losers (inst, open24, 1H open) — same rank source as BT."""
    board = bt.board_open24(maps, hour_ts, vol_idx=vol_idx, rank_h=24)
    rets = board.get("rets") or {}
    vols = board.get("vols") or {}
    if len(rets) < 2:
        return []
    vals = list(rets.values())
    if max(vals) - min(vals) < bt.GATES["min_disp"]:
        return []
    ordered = sorted(rets.items(), key=lambda x: x[1])
    out: list[tuple[str, float, float]] = []
    for inst, rr in ordered:
        if len(out) >= top_n:
            break
        ar = abs(rr)
        if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < bt.GATES["min_vol"]:
            continue
        if rr >= 0:
            continue
        row = (maps.get(inst) or {}).get(hour_ts)
        if not row:
            continue
        o = float(row[1])
        if o <= 0:
            continue
        out.append((inst, float(rr), o))
    return out


def price_anatomy(maps, stamps, ib) -> dict:
    """For each hour's board picks: 1H open vs causal fill at :03."""
    vol_idx = bt.build_vol_prefix(maps)
    drifts: list[float] = []  # (px03 - o1h)/o1h, + = worse for short
    tp_flip: list[bool] = []  # TP@1h path if enter :00 vs :03
    sl_flip: list[bool] = []
    tp = 0.03
    sl = 0.10
    n_hours = 0
    n_pick_hours = 0
    for ts in stamps:
        n_hours += 1
        picks = board_picks(maps, vol_idx, ts)
        if not picks:
            continue
        n_pick_hours += 1
        t03 = int(ts) + BLOCK_MS
        for inst, _rr, o1h in picks:
            px03 = ib.last_px(inst, t03, maps, fetch=False)
            if px03 <= 0:
                px03 = o1h
            e0 = slip_px(o1h, short=True)
            e3 = slip_px(px03, short=True)
            drifts.append((e3 - e0) / e0)
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            try:
                h_b = float(row[2])
                l_b = float(row[3])
            except Exception:
                continue
            tp0 = l_b <= e0 * (1.0 - tp)
            tp3 = l_b <= e3 * (1.0 - tp)
            sl0 = h_b >= e0 * (1.0 + sl)
            sl3 = h_b >= e3 * (1.0 + sl)
            if tp0 != tp3 or sl0 != sl3:
                tp_flip.append(tp0 != tp3)
                sl_flip.append(sl0 != sl3)

    if not drifts:
        return {"n_hours": n_hours, "n_pick_hours": 0}
    worse = sum(1 for d in drifts if d > 0)
    better = sum(1 for d in drifts if d < 0)
    return {
        "n_hours": n_hours,
        "n_pick_hours": n_pick_hours,
        "n_pick_slots": len(drifts),
        "drift_mean_pct": round(mean(drifts) * 100, 4),
        "drift_median_pct": round(median(drifts) * 100, 4),
        "drift_p75_pct": round(sorted(drifts)[int(len(drifts) * 0.75)] * 100, 4),
        "drift_p90_pct": round(sorted(drifts)[int(len(drifts) * 0.90)] * 100, 4),
        "pct_worse_for_short": round(worse / len(drifts) * 100, 2),
        "pct_better_for_short": round(better / len(drifts) * 100, 2),
        "n_tp_outcome_flip_1h": len(tp_flip),
        "n_tp_flip_to_miss": sum(1 for x in tp_flip if x),
        "n_sl_outcome_flip_1h": len(sl_flip),
        "note": "drift uses :03 last_px (~:02 1m close) vs 1H open+slip; TP/SL flip uses 1H OHLC only (conservative)",
    }


def trade_decompose(tr0: list[dict], tr3: list[dict]) -> dict:
    """Compare noblock vs block3m trade lists."""
    def bucket(trades: list[dict]) -> dict:
        hour_open: list[dict] = []
        delayed: list[dict] = []
        by_hour: dict[int, list[dict]] = defaultdict(list)
        for t in trades:
            hk = hour_key(t["entry_ts"])
            by_hour[hk].append(t)
            off = entry_offset_sec(t["entry_ts"], hk)
            if off < 30:
                hour_open.append(t)
            elif off >= 170:
                delayed.append(t)
        return {
            "all": trades,
            "hour_open": hour_open,
            "delayed": delayed,
            "by_hour": by_hour,
        }

    b0 = bucket(tr0)
    b3 = bucket(tr3)

    pnl0 = sum(t["pnl"] for t in tr0)
    pnl3 = sum(t["pnl"] for t in tr3)

    # Same (hour, inst) first entry match
    matched: list[dict] = []
    only0: list[dict] = []
    only3: list[dict] = []
    for hk, lst0 in b0["by_hour"].items():
        lst3 = b3["by_hour"].get(hk, [])
        m3 = {t["inst"]: t for t in lst3}
        inst0 = {t["inst"] for t in lst0}
        for t0 in lst0:
            t3 = m3.get(t0["inst"])
            if t3 is None:
                only0.append(t0)
                continue
            matched.append(
                {
                    "hour_ts": hk,
                    "inst": t0["inst"],
                    "pnl0": t0["pnl"],
                    "pnl3": t3["pnl"],
                    "dpnl": round(t3["pnl"] - t0["pnl"], 4),
                    "entry0_sec": round(entry_offset_sec(t0["entry_ts"], hk), 1),
                    "entry3_sec": round(entry_offset_sec(t3["entry_ts"], hk), 1),
                    "px0": t0.get("entry_px"),
                    "px3": t3.get("entry_px"),
                    "reason0": t0["reason"],
                    "reason3": t3["reason"],
                }
            )
        for t3 in lst3:
            if t3["inst"] not in inst0:
                only3.append(t3)

    matched.sort(key=lambda x: x["dpnl"])
    worse_matched = [m for m in matched if m["dpnl"] < -0.01]
    better_matched = [m for m in matched if m["dpnl"] > 0.01]

    # Hour-open only in noblock: what if same exit but :03 entry px?
    ho = b0["hour_open"]
    ho_pnl = sum(t["pnl"] for t in ho)
    ho_n = len(ho)
    ho_tp = sum(1 for t in ho if t["reason"] == "tp")
    ho_sl = sum(1 for t in ho if t["reason"] == "sl")

    delayed3 = b3["delayed"]
    d3_pnl = sum(t["pnl"] for t in delayed3)
    d3_n = len(delayed3)

    exit_flip = sum(
        1 for m in matched if m["reason0"] != m["reason3"]
    )

    px_worse = [
        m
        for m in matched
        if m.get("px0") and m.get("px3") and float(m["px3"]) > float(m["px0"])
    ]

    return {
        "pnl_noblock_trades_sum": round(pnl0, 2),
        "pnl_block3m_trades_sum": round(pnl3, 2),
        "n_trades_noblock": len(tr0),
        "n_trades_block3m": len(tr3),
        "n_hour_open_noblock": ho_n,
        "hour_open_pnl_noblock": round(ho_pnl, 2),
        "hour_open_tp_sl": f"tp={ho_tp} sl={ho_sl}",
        "n_delayed_block3m": d3_n,
        "delayed_pnl_block3m": round(d3_pnl, 2),
        "n_matched_same_hour_inst": len(matched),
        "matched_dpnl_sum": round(sum(m["dpnl"] for m in matched), 2),
        "n_matched_worse_block3m": len(worse_matched),
        "n_matched_better_block3m": len(better_matched),
        "n_exit_reason_flip": exit_flip,
        "n_only_noblock": len(only0),
        "only_noblock_pnl": round(sum(t["pnl"] for t in only0), 2),
        "n_only_block3m": len(only3),
        "only_block3m_pnl": round(sum(t["pnl"] for t in only3), 2),
        "n_matched_higher_entry_px_block3m": len(px_worse),
        "worst5_matched": matched[:5],
        "best5_matched_block3m": matched[-5:][::-1],
        "sample_only_noblock": [
            {
                "inst": t["inst"],
                "entry_sec": round(entry_offset_sec(t["entry_ts"], hour_key(t["entry_ts"])), 1),
                "pnl": t["pnl"],
                "reason": t["reason"],
            }
            for t in sorted(only0, key=lambda x: -x["pnl"])[:8]
        ],
    }


def main() -> None:
    y, m = 2026, 6
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    t_lo, t_hi = month_bounds(y, m)
    print("load panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t_lo - bt.DAY_MS, t_hi)
    stamps = [t for t in ob._all_hour_stamps(maps) if t_lo <= t < t_hi]
    print(f"hours={len(stamps)}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo, http_workers=1)
    ib.drop_cache_daily = False

    print("price anatomy...", flush=True)
    anatomy = price_anatomy(maps, stamps, ib)

    print("sim noblock...", flush=True)
    r0 = sim_kw(maps, stamps, ib, 0)
    ib.drop_cache()
    gc.collect()
    print("sim block3m...", flush=True)
    r3 = sim_kw(maps, stamps, ib, 180)
    decomp = trade_decompose(r0.get("trades") or [], r3.get("trades") or [])

    grid_ref = json.loads(
        (ROOT / "runs" / "bt_flows" / "F_sl10_20260608_blockfirst3m_grid.json").read_text(
            encoding="utf-8"
        )
    )
    ref = {
        r["entry_block_first_sec"]: r
        for r in grid_ref.get("results", [])
        if r.get("month") == m and r.get("year") == y
    }

    out = {
        "month": f"{y}-{m:02d}",
        "parity": "F_sl10 compound eq*0.95/8; block_first 0 vs 180; last=0",
        "grid_ref_pnl": {
            "noblock": ref.get(0, {}).get("pnl"),
            "block3m": ref.get(180, {}).get("pnl"),
            "delta": round(
                float(ref.get(0, {}).get("pnl") or 0)
                - float(ref.get(180, {}).get("pnl") or 0),
                2,
            ),
        },
        "sim_rerun": {
            "noblock_pnl": r0.get("pnl"),
            "block3m_pnl": r3.get("pnl"),
            "noblock_n_enter": r0.get("n_enter"),
            "block3m_n_enter": r3.get("n_enter"),
            "noblock_n_day_melt": r0.get("n_day_melt"),
            "block3m_n_day_melt": r3.get("n_day_melt"),
        },
        "price_anatomy": anatomy,
        "trade_decompose": decomp,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== block_first3m gap cause analysis {y}-{m:02d} ===",
        "",
        f"Grid PnL: noblock={out['grid_ref_pnl']['noblock']} block3m={out['grid_ref_pnl']['block3m']} delta={out['grid_ref_pnl']['delta']}",
        "",
        "--- Price anatomy (board picks: 1H open vs :03 fill) ---",
        f"  pick-slots={anatomy.get('n_pick_slots')} worse-for-short={anatomy.get('pct_worse_for_short')}% "
        f"mean_drift={anatomy.get('drift_mean_pct')}% median={anatomy.get('drift_median_pct')}%",
        f"  1H TP/SL outcome flip (rough): {anatomy.get('n_tp_outcome_flip_1h')} slots",
        "",
        "--- Trade decompose ---",
        f"  hour-open entries (noblock only): n={decomp.get('n_hour_open_noblock')} pnl={decomp.get('hour_open_pnl_noblock')} {decomp.get('hour_open_tp_sl')}",
        f"  delayed >=:02:50 entries (block3m): n={decomp.get('n_delayed_block3m')} pnl={decomp.get('delayed_pnl_block3m')}",
        f"  matched same (hour,inst): n={decomp.get('n_matched_same_hour_inst')} sum_dpnl={decomp.get('matched_dpnl_sum')}",
        f"  exit reason flip: {decomp.get('n_exit_reason_flip')}",
        f"  only noblock: n={decomp.get('n_only_noblock')} pnl={decomp.get('only_noblock_pnl')}",
        f"  only block3m: n={decomp.get('n_only_block3m')} pnl={decomp.get('only_block3m_pnl')}",
        f"  block3m higher entry px (matched): {decomp.get('n_matched_higher_entry_px_block3m')}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
