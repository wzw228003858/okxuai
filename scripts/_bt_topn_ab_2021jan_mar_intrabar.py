#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TopN A/B · 2021-01..03 · cascade · compound.

Axes: top_n ∈ {3,4,5}. Rest: v0.5.63 F_sl10 (min_abs 5%, displace, melt17,
consec SL, top3_all OFF, fullbook OFF, max_slots=8).
Months sequential; top_n parallel per month.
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
YEAR = 2021
MONTHS = tuple(
    int(x)
    for x in (os.environ.get("BT_MONTHS") or "1,2,3").split(",")
    if str(x).strip()
)
TOPNS = tuple(
    int(x)
    for x in (os.environ.get("BT_TOPNS") or "3,4,5").split(",")
    if str(x).strip()
)
MIN_ABS = float(os.environ.get("BT_MIN_ABS") or 0.05)
N_WORKERS = int(
    os.environ.get("BT_WORKERS")
    or max(1, min(3, (os.cpu_count() or 4) - 2, len(TOPNS)))
)
_OUT_TAG = (os.environ.get("BT_OUT_TAG") or "2021jan_mar_topn").strip()
OUT = FLOW / f"topn_ab_{_OUT_TAG}_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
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


def _ym_tag(year: int, month: int) -> str:
    return f"{year}{_MON[month]}"


def _job(year: int, month: int, top_n: int) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "16")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    ym = _ym_tag(year, month)
    tag = f"top{int(top_n)}"
    daily = FLOW / f"topn_{tag}_{ym}_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"[{ym}/{tag}] start", flush=True)

    t0_dt = datetime(year, month, 1, tzinfo=BJ)
    t1_dt = (
        datetime(year + 1, 1, 1, tzinfo=BJ)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=BJ)
    )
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
    if not stamps:
        return {"year": year, "month": month, "ym": ym, "top_n": top_n, "error": "no_stamps"}
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"[{ym}/{tag}] hours={len(stamps)} range={rng}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = MIN_ABS
    bt.TOP_N = int(top_n)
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
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    out = {
        "year": year,
        "month": month,
        "ym": ym,
        "top_n": int(top_n),
        "min_abs_ret": MIN_ABS,
        "range": rng,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_day_melt": r.get("n_day_melt"),
        "stopped_min_eq": r.get("stopped_min_eq"),
        "daily_csv": str(daily),
    }
    print(
        f"[{ym}/{tag}] DONE pnl={float(out['pnl'] or 0):+.1f} end={out['equity_end']} "
        f"dd={out['dd']}% ent={out['n_enter']}",
        flush=True,
    )
    return out


def _run_month(year: int, month: int) -> list[dict]:
    ym = _ym_tag(year, month)
    print(f"--- month {ym} jobs={len(TOPNS)} workers={N_WORKERS} ---", flush=True)
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=N_WORKERS) as ex:
        futs = {ex.submit(_job, year, month, n): n for n in TOPNS}
        for fut in as_completed(futs):
            rows.append(fut.result())
    return sorted(rows, key=lambda r: int(r.get("top_n") or 0))


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    n_jobs = len(MONTHS) * len(TOPNS)
    print(
        f"parity: top_n A/B | months={list(MONTHS)} | cascade | compound | "
        f"jobs={n_jobs} workers/mo={N_WORKERS} eq0={EQ0} topns={list(TOPNS)} "
        f"min_abs={MIN_ABS} max_slots={MAX_SLOTS}",
        flush=True,
    )
    by_month: dict[str, list[dict]] = {}
    for m in MONTHS:
        by_month[_ym_tag(YEAR, m)] = _run_month(YEAR, m)
        gc.collect()

    lines = [
        "=== top_n A/B · 2021-01..03 INTRABAR ===",
        f"eq0={EQ0} workers/mo={N_WORKERS} min_abs={MIN_ABS*100:.0f}% "
        f"max_slots={MAX_SLOTS} gates=v0.5.63-like",
        "",
    ]
    compare = []
    for m in MONTHS:
        ym = _ym_tag(YEAR, m)
        ordered = by_month[ym]
        lines.append(f"--- {YEAR}-{m:02d} ({calendar.month_abbr[m]}) ---")
        lines.append(
            f"{'topN':>5} {'pnl':>10} {'end':>10} {'dd%':>6} {'win%':>5} "
            f"{'ent':>5} {'tp':>5} {'sl':>4}"
        )
        base = next((r for r in ordered if int(r.get("top_n") or 0) == 3), None)
        best = max(
            (r for r in ordered if r.get("pnl") is not None),
            key=lambda r: float(r["pnl"]),
            default=None,
        )
        for r in ordered:
            mark = "*" if int(r.get("top_n") or 0) == 3 else " "
            lines.append(
                f"{int(r.get('top_n') or 0):5d}{mark} "
                f"{float(r.get('pnl') or 0):+10.1f} {float(r.get('equity_end') or 0):10.1f} "
                f"{float(r.get('dd') or 0):6.1f} {float(r.get('win_exit_pct') or 0):5.1f} "
                f"{int(r.get('n_enter') or 0):5d} {int(r.get('n_tp') or 0):5d} "
                f"{int(r.get('n_sl') or 0):4d}"
            )
        if best and base:
            lines.append(
                f"best=top{best['top_n']} pnl={float(best['pnl']):+.1f} | "
                f"live top3={float(base['pnl']):+.1f}"
            )
            compare.append(
                {
                    "ym": ym,
                    "best_top_n": best["top_n"],
                    "best_pnl": best["pnl"],
                    "top3_pnl": base["pnl"],
                }
            )
        lines.append("")

    lines.append("--- best vs live top3 ---")
    for c in compare:
        lines.append(
            f"{c['ym']}: best=top{c['best_top_n']} "
            f"pnl={float(c['best_pnl']):+.1f} | top3={float(c['top3_pnl']):+.1f}"
        )

    summary = {
        "windows": [f"{YEAR}-{m:02d}" for m in MONTHS],
        "eq0": EQ0,
        "topns": list(TOPNS),
        "min_abs_ret": MIN_ABS,
        "by_month": by_month,
        "compare": compare,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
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
