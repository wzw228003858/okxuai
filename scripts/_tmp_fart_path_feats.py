# -*- coding: utf-8 -*-
"""Compare ease-after-early-mae on v2 hits (seed vs trail miskills)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
MIN = 60_000
HOUR = 3_600_000
TAG = "A_bj01_sm_slv06_pnut"


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def feats(by, entry_px, em, fire_t):
    peak = mae = 0.0
    saw_mae2 = False
    t_mae2 = None
    eased_after_mae2 = False  # after mae2, close once > -1%
    eased_after_mae3 = False
    saw_mae3 = False
    max_rc_after_mae2 = -9.0
    green_after_mae2 = False
    tt = em
    while tt <= fire_t:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        _o, h, l, c = got
        if h <= 0 or l <= 0 or c <= 0:
            tt += MIN
            continue
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        peak = max(peak, fav)
        mae = max(mae, adv)
        if mae >= 0.02 and not saw_mae2:
            saw_mae2 = True
            t_mae2 = tt
        if mae >= 0.03 and not saw_mae3:
            saw_mae3 = True
        if saw_mae2:
            max_rc_after_mae2 = max(max_rc_after_mae2, rc)
            if rc > -0.01:
                eased_after_mae2 = True
            if rc >= 0:
                green_after_mae2 = True
        if saw_mae3 and rc > -0.015:
            eased_after_mae3 = True
        tt += MIN
    hold_m = (fire_t - em) // MIN + 1
    return {
        "hold_m": hold_m,
        "peak": round(peak * 100, 3),
        "mae": round(mae * 100, 3),
        "ease_mae2_rcgt_m1": eased_after_mae2,
        "green_after_mae2": green_after_mae2,
        "ease_mae3_rcgt_m15": eased_after_mae3,
        "max_rc_after_mae2": round(max_rc_after_mae2 * 100, 3),
        "mae2_hold": None if t_mae2 is None else (t_mae2 - em) // MIN + 1,
    }


def main():
    v2 = json.loads((FLOW / "F_probe_bj01_fart_exit_screen_v2.json").read_text(encoding="utf-8"))
    # sample: seed + worst trail miskills + a few saved
    want = []
    for h in v2["hits"]:
        if "FARTCOIN" in h["inst"] and h["entry_bj"].startswith("2025-02-23"):
            want.append(h)
    trail_mis = [h for h in v2["miskills"] if h["base_reason"] == "trail"]
    trail_mis = sorted(trail_mis, key=lambda x: x["delta"])[:10]
    want.extend(trail_mis)
    want.extend([h for h in v2["saved"] if h["base_reason"] in ("sl", "shallow_mae")][:5])

    keep_ms = ovn._ms(ovn._win("jan25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4)
    ib.drop_cache_daily = False

    # index trades
    trades = {}
    for lab in set(h["lab"] for h in want):
        rows = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        for t in rows:
            key = (lab, t.get("inst"), str(t.get("entry_bj") or "")[:19])
            trades[key] = t

    print("tag | inst | hold | peak | mae | ease2 | green2 | ease3 | maxRcAfter2 | mae2@ | base | d")
    for h in want:
        key = (h["lab"], h["inst"], h["entry_bj"][:19])
        t = trades.get(key)
        if not t:
            print("MISSING", key)
            continue
        et = float(t["entry_ts"])
        xt = float(t["exit_ts"])
        if et < 1e12:
            et *= 1000
            xt *= 1000
        em = int(et) // MIN * MIN
        # reconstruct fire_t from fire_bj approx: use hold_m_fire
        fire_t = em + (h["hold_m_fire"] - 1) * MIN
        by = load_bars(ib, h["inst"], em, int(xt))
        f = feats(by, float(t["entry_px"]), em, fire_t)
        print(
            f"{h['tag'][:3]} | {h['inst'][:14]:14} | {f['hold_m']:4} | {f['peak']:5} | {f['mae']:5} | "
            f"{str(f['ease_mae2_rcgt_m1']):5} | {str(f['green_after_mae2']):5} | {str(f['ease_mae3_rcgt_m15']):5} | "
            f"{f['max_rc_after_mae2']:7} | {f['mae2_hold']} | {h['base_reason']} | {h['delta']:+.0f}"
        )


if __name__ == "__main__":
    main()
