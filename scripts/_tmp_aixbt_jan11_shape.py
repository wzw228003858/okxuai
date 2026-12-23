# -*- coding: utf-8 -*-
"""Dump AIXBT 2025-01-11 short SL 1m path shape (seed for new exit rule)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
MIN = 60_000
INST = "AIXBT-USDT-SWAP"
ENTRY = 0.50776061
EM = 1736524800000  # 2025-01-11 00:00 BJ
EXIT = 1736531099999  # 01:44:59


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%H:%M")


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by: dict[int, tuple] = {}
    href = (EM // HOUR) * HOUR
    while href <= (EXIT // HOUR) * HOUR:
        for r in ib._hour_rows(INST, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR

    # short: fav=down, adv=up vs entry
    peak_fav = 0.0  # best short profit (price down)
    mae = 0.0  # adverse (price up)
    peak_fav_ts = None
    mae_ts = None
    first_adv1 = None  # first close adverse >=1% (price up 1%)
    first_adv2 = None
    first_adv3 = None
    first_fav05 = None
    first_fav1 = None
    reclaim_after_adv = False  # price back to entry after first adverse
    soft_fav_hold = None  # first reach fav>=1% hold_m
    rows_out = []
    tt = (EM // MIN) * MIN
    end = (EXIT // MIN) * MIN
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        o, h, l, c = got
        fav = (ENTRY - l) / ENTRY  # short MFE on bar
        adv = (h - ENTRY) / ENTRY  # short MAE on bar
        rc = (ENTRY - c) / ENTRY  # short close ret (+ good for short)
        px_rc = c / ENTRY - 1.0  # price close vs entry
        hold_m = (tt - EM) // MIN + 1
        if fav > peak_fav:
            peak_fav = fav
            peak_fav_ts = tt
        if adv > mae:
            mae = adv
            mae_ts = tt
        if first_fav05 is None and peak_fav >= 0.005 - 1e-15:
            first_fav05 = (hold_m, tt, peak_fav)
        if first_fav1 is None and peak_fav >= 0.01 - 1e-15:
            first_fav1 = (hold_m, tt, peak_fav)
            soft_fav_hold = hold_m
        if first_adv1 is None and px_rc >= 0.01 - 1e-15:
            first_adv1 = (hold_m, tt, px_rc)
        if first_adv2 is None and px_rc >= 0.02 - 1e-15:
            first_adv2 = (hold_m, tt, px_rc)
        if first_adv3 is None and px_rc >= 0.03 - 1e-15:
            first_adv3 = (hold_m, tt, px_rc)
        if first_adv1 is not None and c <= ENTRY + 1e-15:
            reclaim_after_adv = True
        rows_out.append(
            {
                "bj": bj(tt),
                "hold_m": hold_m,
                "o": round(o, 6),
                "h": round(h, 6),
                "l": round(l, 6),
                "c": round(c, 6),
                "fav_pct": round(fav * 100, 3),
                "adv_pct": round(adv * 100, 3),
                "rc_short_pct": round(rc * 100, 3),
                "px_rc_pct": round(px_rc * 100, 3),
                "peak_fav_pct": round(peak_fav * 100, 3),
                "mae_pct": round(mae * 100, 3),
            }
        )
        tt += MIN

    # print milestones every ~5m + key moments
    print(f"AIXBT short entry={ENTRY} {bj(EM)} -> SL {bj(end)}")
    print(
        f"peak_fav={peak_fav*100:.3f}% @{bj(peak_fav_ts) if peak_fav_ts else '?'} "
        f"mae={mae*100:.3f}% @{bj(mae_ts) if mae_ts else '?'}"
    )
    print(f"first_fav05={first_fav05} first_fav1={first_fav1} soft_hold={soft_fav_hold}")
    print(f"first_adv1={first_adv1} first_adv2={first_adv2} first_adv3={first_adv3}")
    print(f"reclaim_after_first_adv1={reclaim_after_adv}")
    print("--- path (every bar until SL) ---")
    for r in rows_out:
        mark = ""
        if r["hold_m"] in (1, 5, 10, 15, 30, 45, 60, 75, 90, 105) or r["hold_m"] >= 100:
            mark = " <<"
        if abs(r["px_rc_pct"]) >= 1.0 or r["mae_pct"] >= 3 or r["peak_fav_pct"] >= 1:
            if not mark:
                mark = " *"
        if r["hold_m"] % 5 == 1 or mark:
            print(
                f"  {r['bj']} m={r['hold_m']:3d} c={r['c']:.5f} "
                f"px={r['px_rc_pct']:+6.2f}% short_rc={r['rc_short_pct']:+6.2f}% "
                f"peakFav={r['peak_fav_pct']:5.2f}% mae={r['mae_pct']:5.2f}%{mark}"
            )

    # summary shape features at fire/SL
    last = rows_out[-1]
    shape = {
        "side": "short",
        "hold_m_at_sl": last["hold_m"],
        "peak_fav_pct": round(peak_fav * 100, 3),
        "peak_fav_hold_m": (peak_fav_ts - EM) // MIN + 1 if peak_fav_ts else None,
        "mae_at_sl_pct": round(mae * 100, 3),
        "px_rc_at_sl_pct": last["px_rc_pct"],
        "soft_fav1_hold_m": soft_fav_hold,
        "first_adv1_hold_m": first_adv1[0] if first_adv1 else None,
        "first_adv2_hold_m": first_adv2[0] if first_adv2 else None,
        "first_adv3_hold_m": first_adv3[0] if first_adv3 else None,
        "reclaim_after_adv1": reclaim_after_adv,
        "never_fav_ge_1pct": soft_fav_hold is None,
        "sl_within_2h": last["hold_m"] <= 120,
    }
    out = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
    (out / "F_diag_aixbt_jan11_shape.json").write_text(
        json.dumps({"shape": shape, "path_n": len(rows_out), "milestones": {
            "first_fav05": first_fav05,
            "first_fav1": first_fav1,
            "first_adv1": first_adv1,
            "first_adv2": first_adv2,
            "first_adv3": first_adv3,
        }}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("--- shape ---")
    print(json.dumps(shape, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
