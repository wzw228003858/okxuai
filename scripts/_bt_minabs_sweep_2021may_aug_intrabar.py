#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""min_abs_ret sweep · 2021-05..08 · cascade intrabar · compound.

Same thr grid as Apr: 5,8,10,12,14,15,16,18,20. Months sequential; thr parallel.
Rest: v0.5.62 F_sl10 (displace, melt17, consec SL, top3_all OFF, fullbook OFF).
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
    for x in (os.environ.get("BT_MONTHS") or "5,6,7,8").split(",")
    if str(x).strip()
)
THRS_PCT = tuple(
    float(x)
    for x in (
        os.environ.get("BT_MINABS_SWEEP") or "5,8,10,12,14,15,16,18,20"
    ).split(",")
    if str(x).strip()
)
N_WORKERS = int(
    os.environ.get("BT_WORKERS")
    or max(1, min(6, (os.cpu_count() or 4) - 2, len(THRS_PCT)))
)
_OUT_TAG = (os.environ.get("BT_OUT_TAG") or "").strip()
if not _OUT_TAG:
    if MONTHS == (5, 6, 7, 8):
        _OUT_TAG = "2021may_aug"
    elif MONTHS == (9, 10, 11, 12):
        _OUT_TAG = "2021sep_dec"
    else:
        _OUT_TAG = "2021m" + "_".join(str(m) for m in MONTHS)
OUT = FLOW / f"minabs_sweep_{_OUT_TAG}_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")
_MON = {1: "jan", 2: "feb", 3: "mar", 4: "apr", 5: "may", 6: "jun", 7: "jul", 8: "aug",
        9: "sep", 10: "oct", 11: "nov", 12: "dec"}


def _ym_tag(year: int, month: int) -> str:
    return f"{year}{_MON[month]}"


def _job(year: int, month: int, min_abs_pct: float) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "16")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    min_abs = float(min_abs_pct) / 100.0
    ym = _ym_tag(year, month)
    tag = f"minabs{int(round(min_abs_pct)):02d}"
    daily = FLOW / f"minabs_{tag}_{ym}_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"[{ym}/{tag}] start", flush=True)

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
    if not stamps:
        return {
            "year": year,
            "month": month,
            "ym": ym,
            "min_abs_pct": float(min_abs_pct),
            "error": "no_stamps",
        }
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"[{ym}/{tag}] hours={len(stamps)} range={rng}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = min_abs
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
        "min_abs_pct": float(min_abs_pct),
        "min_abs_ret": min_abs,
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
    print(f"--- month {ym} jobs={len(THRS_PCT)} workers={N_WORKERS} ---", flush=True)
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=N_WORKERS) as ex:
        futs = {ex.submit(_job, year, month, p): p for p in THRS_PCT}
        for fut in as_completed(futs):
            rows.append(fut.result())
    return sorted(rows, key=lambda r: float(r.get("min_abs_pct") or 0))


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    n_jobs = len(MONTHS) * len(THRS_PCT)
    print(
        f"parity: min_abs sweep | 2021 months={list(MONTHS)} | cascade | compound | "
        f"jobs={n_jobs} workers/mo={N_WORKERS} eq0={EQ0} thrs={list(THRS_PCT)}",
        flush=True,
    )
    by_month: dict[str, list[dict]] = {}
    for m in MONTHS:
        by_month[_ym_tag(YEAR, m)] = _run_month(YEAR, m)
        gc.collect()

    # per-month txt + combined
    lines = [
        "=== min_abs_ret sweep · 2021-05..08 INTRABAR ===",
        f"eq0={EQ0} workers/mo={N_WORKERS} max_abs=30% gates=v0.5.62",
        "",
    ]
    compare_rows = []
    for m in MONTHS:
        ym = _ym_tag(YEAR, m)
        ordered = by_month[ym]
        mo_out = FLOW / f"minabs_sweep_{ym}_intrabar_eq{int(EQ0)}.json"
        mo_out.write_text(
            json.dumps(
                {"window": f"{YEAR}-{m:02d}", "eq0": EQ0, "combos": ordered},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        lines.append(f"--- {YEAR}-{m:02d} ({calendar.month_abbr[m]}) ---")
        lines.append(
            f"{'min%':>5} {'pnl':>10} {'end':>10} {'dd%':>6} {'win%':>5} "
            f"{'ent':>5} {'tp':>5} {'sl':>4}"
        )
        best = max(
            (r for r in ordered if r.get("pnl") is not None),
            key=lambda r: float(r["pnl"]),
            default=None,
        )
        base = next((r for r in ordered if float(r.get("min_abs_pct") or 0) == 10), None)
        for r in ordered:
            mark = "*" if float(r.get("min_abs_pct") or 0) == 10.0 else " "
            lines.append(
                f"{float(r.get('min_abs_pct') or 0):5.0f}{mark} "
                f"{float(r.get('pnl') or 0):+10.1f} {float(r.get('equity_end') or 0):10.1f} "
                f"{float(r.get('dd') or 0):6.1f} {float(r.get('win_exit_pct') or 0):5.1f} "
                f"{int(r.get('n_enter') or 0):5d} {int(r.get('n_tp') or 0):5d} "
                f"{int(r.get('n_sl') or 0):4d}"
            )
        if best and base:
            lines.append(
                f"best={best['min_abs_pct']:.0f}% pnl={float(best['pnl']):+.1f} | "
                f"live10={float(base['pnl']):+.1f}"
            )
            compare_rows.append(
                {
                    "ym": ym,
                    "best_pct": best["min_abs_pct"],
                    "best_pnl": best["pnl"],
                    "live10_pnl": base["pnl"],
                }
            )
        lines.append("")

    lines.append("--- best vs live10 ---")
    for c in compare_rows:
        lines.append(
            f"{c['ym']}: best={float(c['best_pct']):.0f}% "
            f"pnl={float(c['best_pnl']):+.1f} | 10%={float(c['live10_pnl']):+.1f}"
        )

    summary = {
        "windows": [f"{YEAR}-{m:02d}" for m in MONTHS],
        "eq0": EQ0,
        "thrs_pct": list(THRS_PCT),
        "by_month": by_month,
        "compare": compare_rows,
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
