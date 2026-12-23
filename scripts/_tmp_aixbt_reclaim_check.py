# -*- coding: utf-8 -*-
import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
HOUR, MIN = 3_600_000, 60_000
ib = IntraBarResolver(offline=False)
ib.drop_cache_daily = False
FULL = json.loads((FLOW / "F_probe_bj01_aixbt_h60deep_v2_fullbook.json").read_text(encoding="utf-8"))
for r in FULL["rows"]:
    lab, sym = r["lab"], r["sym"]
    trades = json.loads((FLOW / f"F_trades_A_bj01_sm_slv06_aave_{lab}.json").read_text(encoding="utf-8"))
    t = next(
        x
        for x in trades
        if x.get("inst", "").startswith(sym + "-")
        and str(x.get("entry_bj")) == r["entry_bj"]
        and x.get("side") == "short"
    )
    em = int(t["entry_ts"])
    exit_ms = int(t["exit_ts"])
    entry = float(t["entry_px"])
    by = {}
    href = (em // HOUR) * HOUR
    end = em + 72 * HOUR
    while href <= end:
        for row in ib._hour_rows(t["inst"], "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(row[0]))
                by[ts] = tuple(float(x) for x in row[1:5])
            except Exception:
                pass
        href += HOUR
    t0 = (em // MIN) * MIN
    dump1 = dump5 = None
    fire_h = int(r["fire_hold_m"])
    reclaim_any = reclaim_before_fire = None
    after5_min_before_fire = None
    peak_after5_before_fire = None
    tt = t0
    while tt <= exit_ms:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        _o, _h, _l, c = got
        hold = (tt - t0) // MIN + 1
        adv = (c - entry) / entry
        if dump1 is None and adv >= 0.01 - 1e-15:
            dump1 = hold
        if dump5 is None and adv >= 0.05 - 1e-15:
            dump5 = hold
        if dump5 is not None and hold > dump5 and hold <= fire_h:
            after5_min_before_fire = (
                adv if after5_min_before_fire is None else min(after5_min_before_fire, adv)
            )
            peak_after5_before_fire = (
                adv if peak_after5_before_fire is None else max(peak_after5_before_fire, adv)
            )
        if dump1 is not None and c <= entry + 1e-15:
            if reclaim_any is None:
                reclaim_any = hold
            if hold <= fire_h and reclaim_before_fire is None:
                reclaim_before_fire = hold
        tt += MIN
    ease_bf = None
    if peak_after5_before_fire is not None and after5_min_before_fire is not None:
        ease_bf = round((peak_after5_before_fire - after5_min_before_fire) * 100, 2)
    print(
        f"{lab} {sym:6} tag={r['tag']:7} d1={dump1} d5={dump5} fire={fire_h} "
        f"rec_any={reclaim_any} rec_bf={reclaim_before_fire} "
        f"after5_min_bf={None if after5_min_before_fire is None else round(after5_min_before_fire*100,2)} "
        f"ease_bf={ease_bf} nb={r['noblock_reason']} Δ={r['delta']:+.1f}"
    )
