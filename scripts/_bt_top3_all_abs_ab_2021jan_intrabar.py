#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/B: require_top_n_all_abs ON vs OFF · 2021年1月 · 下钻级联 · 双进程并行."""
from __future__ import annotations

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
OUT = FLOW / f"top3_all_abs_ab_2021jan_intrabar_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")


def _job(require_all: bool) -> dict:
    os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
    os.environ.setdefault("BT_INTRA_MAX_FILES", "20")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT / "src"))

    import retest_F_live_now as bt  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402
    import retest_live_8slot_hold18_last1y as h18  # noqa: E402
    import retest_live_onboard_offboard as ob  # noqa: E402
    from bt_intrabar import IntraBarResolver  # noqa: E402

    label = "on" if require_all else "off"
    daily = FLOW / f"top3_all_abs_{label}_2021jan_intrabar_eq{int(EQ0)}_daily.csv"
    print(f"[{label}] start require_top_n_all_abs={require_all}", flush=True)

    t0_dt = datetime(2021, 1, 1, tzinfo=BJ)
    t1_dt = datetime(2021, 2, 1, tzinfo=BJ)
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
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"[{label}] hours={len(stamps)} range={rng}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=int(stamps[0]), http_workers=1)
    ib.drop_cache_daily = True
    bt.GATES["min_abs_ret"] = 0.10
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
        require_top_n_all_abs=bool(require_all),
        fullbook_loss_frac=0.75,
        fullbook_loss_flat=True,
        fullbook_loss_hold_h=1.0,
        stop_at_min_eq=True,
    )
    n_by = dict(getattr(ib, "n_by_bar", {}) or {})
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    out = {
        "label": label,
        "require_top_n_all_abs": require_all,
        "range": rng,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "n_by_bar": n_by,
        "n_day_melt": r.get("n_day_melt"),
        "n_fullbook_trip": r.get("n_fullbook_trip"),
        "stopped_min_eq": r.get("stopped_min_eq"),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "daily_csv": str(daily),
    }
    print(
        f"[{label}] DONE pnl={float(out['pnl'] or 0):+.1f} end={out['equity_end']} "
        f"ent={out['n_enter']}",
        flush=True,
    )
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        "parity: top3_all_abs A/B | 2021-01 | cascade | compound | "
        "jobs=2 workers=2 parallel",
        flush=True,
    )
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(_job, True): "on", ex.submit(_job, False): "off"}
        for fut in as_completed(futs):
            rows.append(fut.result())
    on = next(x for x in rows if x["label"] == "on")
    off = next(x for x in rows if x["label"] == "off")
    delta = float(off["pnl"] or 0) - float(on["pnl"] or 0)
    summary = {
        "window": "2021-01",
        "eq0": EQ0,
        "parallel_workers": 2,
        "on": on,
        "off": off,
        "delta_off_minus_on_pnl": round(delta, 2),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== 前三均≤-10% ON vs OFF · 2021年1月 INTRABAR (并行) ===",
        f"eq0={EQ0} workers=2",
        f"ON : pnl={float(on['pnl'] or 0):+.1f} end={on['equity_end']} dd={on['dd']}% "
        f"win={on['win_exit_pct']}% ent={on['n_enter']} tp={on['n_tp']} sl={on['n_sl']} "
        f"fb={on['n_intrabar_fallback']}/{on['n_intrabar']}",
        f"     daily={on['daily_csv']}",
        f"OFF: pnl={float(off['pnl'] or 0):+.1f} end={off['equity_end']} dd={off['dd']}% "
        f"win={off['win_exit_pct']}% ent={off['n_enter']} tp={off['n_tp']} sl={off['n_sl']} "
        f"fb={off['n_intrabar_fallback']}/{off['n_intrabar']}",
        f"     daily={off['daily_csv']}",
        f"delta(OFF-ON) pnl={delta:+.1f}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("utf-8", errors="replace").decode("utf-8"), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
