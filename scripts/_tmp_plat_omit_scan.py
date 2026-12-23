# -*- coding: utf-8 -*-
"""Find dood long losers that look like overnight plateau→cliff but miss plat v1."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_dood"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
MIN = 60_000
HOUR = 3_600_000


def ts_ms(tr, k):
    v = float(tr[k])
    return int(v * 1000) if v < 1e12 else int(v)


def load_bars(ib, inst, t0, t1):
    out = []
    for href in range((t0 // HOUR) * HOUR, (t1 // HOUR) * HOUR + HOUR, HOUR):
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                pass
    out.sort()
    return out


def shape(bars, entry, ets, xts):
    peak = mae = 0.0
    peak_m = None
    mae_at = {}
    plat_ok = False
    plat_m = None
    t0m = (ets // MIN) * MIN
    first_mae5 = None
    first_rc3 = None
    for t, _o, h, l, c in bars:
        if t + 59_999 < ets:
            continue
        if t > xts:
            break
        if h <= 0 or l <= 0 or c <= 0 or entry <= 0:
            continue
        fav = (h - entry) / entry
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        hold = (t - t0m) // MIN + 1
        if fav > peak:
            peak = fav
            peak_m = hold
        if adv > mae:
            mae = adv
        for hm in (60, 120, 240, 360):
            if hold == hm:
                mae_at[hm] = mae
        if hold >= 360 and mae < 0.03 - 1e-15 and not plat_ok:
            plat_ok = True
            plat_m = hold
        if first_mae5 is None and mae >= 0.05 - 1e-15:
            first_mae5 = (hold, rc, mae)
        if first_rc3 is None and rc <= -0.03 + 1e-15:
            first_rc3 = (hold, rc, mae)
    return {
        "peak": peak,
        "peak_m": peak_m,
        "mae": mae,
        "mae_at": mae_at,
        "plat_ok": plat_ok,
        "plat_m": plat_m,
        "first_mae5": first_mae5,
        "first_rc3": first_rc3,
        "hold": (xts - ets) // MIN + 1,
    }


def why_miss(s):
    reasons = []
    if s["peak"] < 0.01 - 1e-15:
        reasons.append(f"peak_low={s['peak']*100:.2f}%")
    if s["peak"] >= 0.02 - 1e-15:
        reasons.append(f"peak_cap={s['peak']*100:.2f}%")
    if s["peak_m"] is None or s["peak_m"] > 60:
        reasons.append(f"peak_late={s['peak_m']}")
    if not s["plat_ok"]:
        m360 = s["mae_at"].get(360)
        reasons.append(
            f"no_plat mae360={None if m360 is None else round(m360*100,2)}"
        )
    if s["first_mae5"] is None:
        reasons.append("never_mae5")
    elif s["first_mae5"][1] > -0.03 + 1e-15:
        reasons.append(f"mae5_rc_weak={s['first_mae5'][1]*100:.2f}%")
    if s["hold"] < 360:
        reasons.append(f"short_hold={s['hold']}")
    return reasons


def main():
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    # already-hit keys from v1
    hit_keys = {
        ("apr25", "AVAX-USDT-SWAP", "2025-04-13 00:00:00"),
        ("nov25", "UNI-USDT-SWAP", "2025-11-19 00:00:00"),
        ("jan25", "MORPHO-USDT-SWAP", "2025-01-06 01:00:00"),
        ("feb26", "XRP-USDT-SWAP", "2026-02-10 00:00:00"),
        ("apr25", "LPT-USDT-SWAP", "2025-04-10 01:00:00"),
        ("jul26", "ZEC-USDT-SWAP", "2026-07-13 01:00:00"),
        ("dec25", "XPL-USDT-SWAP", "2025-12-10 00:00:00"),
    }
    cands = []
    for lab in LABS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.is_file():
            continue
        for tr in json.loads(p.read_text(encoding="utf-8")):
            if str(tr.get("side")) != "long":
                continue
            pnl = float(tr.get("pnl") or 0)
            if pnl >= -15:  # only meaningful losers
                continue
            inst = str(tr.get("inst") or "")
            ebj = str(tr.get("entry_bj") or "")
            if (lab, inst, ebj) in hit_keys:
                continue
            ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
            if (xts - ets) // MIN + 1 < 300:
                continue
            bars = load_bars(ib, inst, ets, xts)
            s = shape(bars, float(tr["entry_px"]), ets, xts)
            # soft plateau-ish: peak in [0.8%, 2.5%), peak_m<=90, hold>=300, mae eventually >=5%
            if s["peak"] < 0.008 or s["peak"] >= 0.025:
                continue
            if s["peak_m"] is None or s["peak_m"] > 90:
                continue
            if s["first_mae5"] is None and s["mae"] < 0.05:
                continue
            miss = why_miss(s)
            cands.append(
                {
                    "lab": lab,
                    "inst": inst.split("-")[0],
                    "pnl": round(pnl, 1),
                    "reason": tr.get("reason"),
                    "peak": round(s["peak"] * 100, 2),
                    "peak_m": s["peak_m"],
                    "hold": s["hold"],
                    "plat": s["plat_ok"],
                    "mae360": None
                    if 360 not in s["mae_at"]
                    else round(s["mae_at"][360] * 100, 2),
                    "miss": miss,
                    "entry_bj": ebj,
                }
            )
    cands.sort(key=lambda x: x["pnl"])
    print(f"omit-like long losers n={len(cands)} (pnl<=-15 hold>=300 peak[0.8,2.5) by90)")
    for c in cands[:40]:
        print(
            f"  {c['lab']} {c['inst']:10} {c['pnl']:+7.1f} {c['reason']:16} "
            f"peak={c['peak']}%@{c['peak_m']} hold={c['hold']} "
            f"plat={c['plat']} mae360={c['mae360']} miss={c['miss']}"
        )
    # count miss reasons
    from collections import Counter
    ctr = Counter()
    for c in cands:
        for m in c["miss"] or ["would_hit?"]:
            ctr[m.split("=")[0]] += 1
    print("miss reason buckets:", dict(ctr))


if __name__ == "__main__":
    main()
