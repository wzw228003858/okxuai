#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.environ.setdefault("BT_INTRA_CASCADE", "1m")
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
import importlib.util  # noqa: E402

BJ = timezone(timedelta(hours=8))


def _load_mon():
    spec = importlib.util.spec_from_file_location(
        "mon", ROOT / "scripts" / "_live_eq500_hourly_monitor.py"
    )
    mon = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mon)
    return mon


def main() -> int:
    mon = _load_mon()
    sess = json.loads((ROOT / "runs" / "live_session_eq500.json").read_text(encoding="utf-8"))
    rec = json.loads((ROOT / "runs" / "recommend_F_sl10.json").read_text(encoding="utf-8"))
    eq0 = float(sess["eq0"])
    seed = list(sess.get("seed_legs") or [])
    start_ms = int(sess["live_start_ms"])
    hour_ts = int(datetime(2026, 9, 14, 6, tzinfo=BJ).timestamp() * 1000)
    start_hour = (start_ms // bt.HOUR_MS) * bt.HOUR_MS
    stamps = list(range(start_hour, hour_ts + 1, bt.HOUR_MS))
    panel = mon._load_panel()
    maps = bt._maps(panel)
    deny = mon._load_deny(rec)
    params = mon._bt_params(rec)
    ib = IntraBarResolver(
        offline=False, keep_from_ms=start_hour - bt.DAY_MS, http_workers=6
    )
    res = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        eq0=eq0,
        lever=params["lever"],
        cool=params["cool"],
        t0=start_hour,
        t1=hour_ts + bt.HOUR_MS,
        max_slots=params["max_slots"],
        tp=params["tp"],
        sl=params["sl"],
        max_hold_h=int(params["max_hold_h"]),
        sl_cool_h=params["sl_inst_cool_h"],
        entry_window_sec=0,
        entry_block_last_sec=params["entry_block_last_sec"],
        entry_block_last_require_live=bool(
            params.get("entry_block_last_require_live", False)
        ),
        keep_trades=True,
        seed_open=seed,
        intrabar=ib,
        eod_flat=False,
    )
    tr = list(res.get("trades") or [])
    print(
        f"n_trades={len(tr)} eq={res.get('equity')} "
        f"n_intrabar={res.get('n_intrabar')} fallback={res.get('n_intrabar_fallback')}"
    )
    for t in tr:
        ets = int(t.get("entry_ts") or 0)
        xts = int(t.get("exit_ts") or 0)
        in_h = (hour_ts <= ets < hour_ts + bt.HOUR_MS) or (
            hour_ts <= xts < hour_ts + bt.HOUR_MS
        )
        if not in_h:
            continue
        et = datetime.fromtimestamp(ets / 1000, BJ).strftime("%H:%M:%S") if ets else "-"
        xt = datetime.fromtimestamp(xts / 1000, BJ).strftime("%H:%M:%S") if xts else "OPEN"
        print(
            f"  {t.get('inst')} entry={et} exit={xt} "
            f"entry_px={t.get('entry_px')} exit_px={t.get('exit_px')} "
            f"reason={t.get('reason')} src={t.get('src') or t.get('hit_src')}"
        )
    open_end = res.get("open_legs_end") or []
    for leg in open_end:
        ets = int(leg.get("entry_ts") or 0)
        if hour_ts <= ets < hour_ts + bt.HOUR_MS:
            print(
                f"  OPEN {leg.get('inst')} entry="
                f"{datetime.fromtimestamp(ets / 1000, BJ):%H:%M:%S} "
                f"entry_px={leg.get('entry_px')}"
            )
    print("by_bar", getattr(ib, "n_by_bar", None), "fallback", ib.n_fallback)
    ib.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
