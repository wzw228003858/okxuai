#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Frozen hour open24 vs mid-hour 1m live re-rank A/B.

Default window: 2022-08. Override: BT_YEAR=2022 BT_MONTH=9
Both: v0.5.64-like (top5, min_abs 5%, 8slot, cascade intrabar, compound).
Hour-open entries identical (open24); only mid-hour refill board differs.
"""
from __future__ import annotations

import calendar
import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
YEAR = int(os.environ.get("BT_YEAR") or 2022)
MONTH = int(os.environ.get("BT_MONTH") or 8)
_MON = {
    1: "jan",
    2: "feb",
    3: "mar",
    4: "apr",
    5: "may",
    6: "jun",
    7: "jul",
    8: "aug",
    9: "sep",
    10: "oct",
    11: "nov",
    12: "dec",
}
YM = f"{YEAR}{_MON[MONTH]}"
OUT = FLOW / f"board_frozen_vs_live1m_{YM}_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
MODES = (
    ("frozen", "hour"),
    ("live1m", "1m"),
)


def _load_1m_closes(insts: list[str], t_lo: int, t_hi: int) -> dict[str, dict[int, float]]:
    sys.path.insert(0, str(ROOT / "src"))
    from okxuai.history import load_stored_candles  # noqa: E402

    out: dict[str, dict[int, float]] = {}
    n_ok = 0
    for i, inst in enumerate(insts):
        try:
            rows = load_stored_candles(inst, "1m") or []
        except Exception:
            continue
        m: dict[int, float] = {}
        for r in rows:
            try:
                ts = int(float(r[0]))
            except Exception:
                continue
            if ts < t_lo or ts > t_hi:
                continue
            try:
                c = float(r[4])
            except Exception:
                continue
            if c > 0:
                m[ts] = c
        if m:
            out[inst] = m
            n_ok += 1
        if (i + 1) % 50 == 0:
            print(f"  1m preload {i+1}/{len(insts)} ok={n_ok}", flush=True)
    print(f"1m closes loaded insts={n_ok}/{len(insts)} range_ms=[{t_lo},{t_hi}]", flush=True)
    return out


def _job(mode: str, refresh: str) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "20")
    for k in ("BT_MONTHS", "BT_MINABS_SWEEP", "BT_TOPNS", "BT_OUT_TAG"):
        os.environ.pop(k, None)

    year = int(os.environ.get("BT_YEAR") or YEAR)
    month = int(os.environ.get("BT_MONTH") or MONTH)
    ym = f"{year}{_MON[month]}"

    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    daily = FLOW / f"board_{mode}_{ym}_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"[{mode}] start board_refresh={refresh} ym={ym}", flush=True)

    t0_dt = datetime(year, month, 1, tzinfo=BJ)
    if month == 12:
        t1_dt = datetime(year + 1, 1, 1, tzinfo=BJ)
    else:
        t1_dt = datetime(year, month + 1, 1, tzinfo=BJ)
    t0 = int(t0_dt.timestamp() * 1000)
    t1 = int(t1_dt.timestamp() * 1000)
    trend_pad = 250 * bt.DAY_MS

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - trend_pad, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t < t1]
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"[{mode}] hours={len(stamps)} range={rng} universe={len(maps)}", flush=True)

    px_1m = None
    if refresh == "1m":
        t_lo = t0 - 24 * bt.HOUR_MS - 60_000
        t_hi = t1 + bt.HOUR_MS
        px_1m = _load_1m_closes(sorted(maps.keys()), t_lo, t_hi)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = 0.05
    bt.TOP_N = 5
    r = a6.simulate_6slot(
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
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        fullbook_loss_frac=0.0,
        fullbook_loss_flat=False,
        fullbook_loss_hold_h=0.0,
        stop_at_min_eq=True,
        board_refresh=refresh,
        px_1m=px_1m,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    out = {
        "mode": mode,
        "board_refresh": refresh,
        "ym": ym,
        "range": rng,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_poll_fill": r.get("n_poll_fill"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_by_bar": dict(getattr(ib, "n_by_bar", {}) or {}),
        "n_day_melt": r.get("n_day_melt"),
        "stopped_min_eq": r.get("stopped_min_eq"),
        "daily_csv": str(daily),
        "px_1m_insts": len(px_1m or {}),
    }
    print(
        f"[{mode}] DONE pnl={float(out['pnl'] or 0):+.1f} end={out['equity_end']} "
        f"dd={out['dd']}% ent={out['n_enter']} tp={out['n_tp']} sl={out['n_sl']} "
        f"refill_mid={out.get('n_refill_mid')}",
        flush=True,
    )
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    for k in ("BT_MONTHS", "BT_MINABS_SWEEP", "BT_TOPNS"):
        os.environ.pop(k, None)
    os.environ["BT_YEAR"] = str(YEAR)
    os.environ["BT_MONTH"] = str(MONTH)
    win = f"{YEAR}-{MONTH:02d}"
    print(
        f"parity: frozen vs live1m board | {win} | cascade | compound | "
        f"jobs=2 workers=2 eq0={EQ0} top_n=5 min_abs=5%",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(_job, mode, ref): mode for mode, ref in MODES}
        for fut in as_completed(futs):
            rows.append(fut.result())
    by = {r["mode"]: r for r in rows}
    ordered = [by[m] for m, _ in MODES if m in by]
    summary = {"window": win, "eq0": EQ0, "combos": ordered}
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== board frozen vs live1m · {win} ({calendar.month_abbr[MONTH]}) INTRABAR ===",
        f"eq0={EQ0} top_n=5 min_abs=5% max_slots=8 gates=v0.5.64-like",
        "note: hour-open both use open24; live1m only re-ranks mid-hour on last closed 1m",
        f"{'mode':8s} {'pnl':>10} {'end':>10} {'dd%':>6} {'win%':>5} "
        f"{'ent':>5} {'tp':>5} {'sl':>4} {'mid':>5}",
    ]
    for r in ordered:
        lines.append(
            f"{r['mode']:8s} {float(r.get('pnl') or 0):+10.1f} "
            f"{float(r.get('equity_end') or 0):10.1f} {float(r.get('dd') or 0):6.1f} "
            f"{float(r.get('win_exit_pct') or 0):5.1f} {int(r.get('n_enter') or 0):5d} "
            f"{int(r.get('n_tp') or 0):5d} {int(r.get('n_sl') or 0):4d} "
            f"{int(r.get('n_refill_mid') or r.get('n_poll_fill') or 0):5d}"
        )
    if "frozen" in by and "live1m" in by:
        df = float(by["live1m"]["pnl"] or 0) - float(by["frozen"]["pnl"] or 0)
        lines.append(
            f"delta live1m-frozen pnl={df:+.1f} "
            f"ent={int(by['live1m'].get('n_enter') or 0)-int(by['frozen'].get('n_enter') or 0):+d}"
        )
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
        sys.stdout.buffer.write(b"\n")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
