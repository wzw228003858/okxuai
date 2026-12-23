#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y live pack: compound + topup500 in parallel (default workers=6)."""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_C = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y.json"
TXT_C = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y.txt"
DAILY_C = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_daily.csv"
OUT_T = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500.json"
TXT_T = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500.txt"
DAILY_T = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500_daily.csv"

_WORKER: dict = {}


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _job(kind: str) -> dict:
    topup = 0.0 if kind == "compound" else 500.0
    daily = DAILY_C if kind == "compound" else DAILY_T
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    stamps = _WORKER["stamps"]
    r = a6.simulate_6slot(
        _WORKER["maps"],
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=topup,
        keep_trades=False,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "kind": kind,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "topup_sum": r.get("topup_sum"),
        "n_topup": r.get("n_topup"),
        "blew": r.get("blew"),
        "blew_day": r.get("blew_day"),
        "range": r.get("range"),
        "n_skip_sl_cool": r.get("n_skip_sl_cool"),
    }


def _write(kind: str, slim: dict) -> None:
    if kind == "compound":
        out, txt = OUT_C, TXT_C
        title = "live_8slot_hold18_last1y COMPOUND"
        slim = {
            **slim,
            "sizing": "COMPOUND eq*0.95/8 seed500 no topup",
        }
    else:
        out, txt = OUT_T, TXT_T
        title = "live_8slot_hold18_last1y TOPUP500"
        slim = {
            **slim,
            "sizing": "COMPOUND eq*0.95/8 + day-end topup-to-500",
        }
    out.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {title} ===",
        f"range={slim.get('range')} pnl={slim.get('pnl')} end={slim.get('equity_end')}",
        f"dd={slim.get('dd')} min_eq={slim.get('min_eq')} blew={slim.get('blew')}",
        f"ent={slim.get('n_enter')} tp={slim.get('n_tp')} sl={slim.get('n_sl')} "
        f"mh={slim.get('n_maxhold')} win%={slim.get('win_exit_pct')}",
        f"topup_sum={slim.get('topup_sum')} n_topup={slim.get('n_topup')}",
        f"wrote {out}",
    ]
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)


def main() -> int:
    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    rng = (
        f"{datetime.fromtimestamp(t0/1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last/1000, BJ):%Y-%m-%d}"
    )
    del maps, stamps_all
    gc.collect()

    kinds = ["compound", "topup"]
    workers = max(1, min(4, int(os.environ.get("BT_WORKERS") or 4), len(kinds)))
    print(f"jobs={len(kinds)} workers={workers} range={rng}", flush=True)

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, int(last)),
    ) as ex:
        futs = {ex.submit(_job, k): k for k in kinds}
        for fut in as_completed(futs):
            kind = futs[fut]
            row = fut.result()
            print(
                f"DONE {kind}: pnl={row['pnl']:+.1f} end={row['equity_end']} "
                f"dd={row['dd']} ent={row['n_enter']}",
                flush=True,
            )
            _write(kind, row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
