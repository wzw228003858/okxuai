# -*- coding: utf-8 -*-
"""PNUT 2025-01-13 long SL：先看形状（特殊出场第 1 步）。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_HOLD_GATE"] = "1m"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_pnut_jan13_shape.json"
BJ = timezone(timedelta(hours=8))
INST = "PNUT-USDT-SWAP"
ENTRY_TS = 1736697600000  # 2025-01-13 00:00 BJ
ENTRY_PX = 0.59437901
EXIT_TS = 1736762519999  # ~18:01 SL
HOUR_MS = 3_600_000
MIN_MS = 60_000


def _bars_1m(ib: IntraBarResolver, t0: int, t1: int) -> list[list]:
    out: list[list] = []
    h0 = (t0 // HOUR_MS) * HOUR_MS
    h1 = (t1 // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(INST, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                t = int(float(r[0]))
            except Exception:
                continue
            if t0 <= t <= t1:
                out.append(r)
    out.sort(key=lambda r: int(float(r[0])))
    return out


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M")


def main() -> None:
    ib = IntraBarResolver(offline=False)
    bars = _bars_1m(ib, ENTRY_TS, EXIT_TS + MIN_MS)
    print("bars", len(bars), "first", _bj(int(bars[0][0])) if bars else None, flush=True)

    peak = 0.0
    peak_ts = ENTRY_TS
    mae = 0.0
    mae_ts = ENTRY_TS
    first: dict[str, dict] = {}
    milestones = [
        ("peak_0.5%", "peak", 0.005),
        ("peak_1%", "peak", 0.01),
        ("peak_2%", "peak", 0.02),
        ("peak_3%", "peak", 0.03),
        ("mae_2%", "mae", 0.02),
        ("mae_3%", "mae", 0.03),
        ("mae_5%", "mae", 0.05),
        ("mae_8%", "mae", 0.08),
        ("mae_9%", "mae", 0.09),
        ("rc_-2%", "rc", -0.02),
        ("rc_-5%", "rc", -0.05),
        ("rc_-8%", "rc", -0.08),
    ]
    reclaim_after_mae3 = False
    soft1_ts = None
    below_entry_streak = 0
    max_below_streak = 0
    path_snap: list[dict] = []
    sm08_would = None  # first minute where peak<1% and mae>=8% and still red

    for r in bars:
        t = int(float(r[0]))
        if t < ENTRY_TS:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        fav = (h - ENTRY_PX) / ENTRY_PX
        adv = (ENTRY_PX - l) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        if fav > peak + 1e-15:
            peak = fav
            peak_ts = t
        if adv > mae + 1e-15:
            mae = adv
            mae_ts = t
        if soft1_ts is None and peak >= 0.01 - 1e-15:
            soft1_ts = t
        for name, kind, thr in milestones:
            if name in first:
                continue
            hit = False
            if kind == "peak" and peak >= thr - 1e-15:
                hit = True
            elif kind == "mae" and mae >= thr - 1e-15:
                hit = True
            elif kind == "rc" and rc <= thr + 1e-15:
                hit = True
            if hit:
                first[name] = {
                    "t": t,
                    "bj": _bj(t),
                    "hold_min": (t - ENTRY_TS) / MIN_MS,
                    "peak": round(peak, 4),
                    "mae": round(mae, 4),
                    "rc": round(rc, 4),
                    "c": c,
                }
        # reclaim: after mae>=3%, close back above entry or above -1%
        if mae >= 0.03 - 1e-15 and rc >= -0.01:
            reclaim_after_mae3 = True
        if rc < 0:
            below_entry_streak += 1
            max_below_streak = max(max_below_streak, below_entry_streak)
        else:
            below_entry_streak = 0
        # sm08L long: peak<1% + mae>=8% + still red on close
        if (
            sm08_would is None
            and peak < 0.01 - 1e-15
            and mae >= 0.08 - 1e-15
            and rc < -1e-15
        ):
            sm08_would = {
                "t": t,
                "bj": _bj(t),
                "hold_min": (t - ENTRY_TS) / MIN_MS,
                "peak": round(peak, 4),
                "mae": round(mae, 4),
                "rc": round(rc, 4),
            }
        hold_m = (t - ENTRY_TS) / MIN_MS
        # sparse path: every 30m + key events
        if hold_m <= 120 and int(hold_m) % 15 == 0:
            path_snap.append(
                {
                    "bj": _bj(t),
                    "hold_min": hold_m,
                    "peak": round(peak, 4),
                    "mae": round(mae, 4),
                    "rc": round(rc, 4),
                }
            )
        elif hold_m > 120 and int(hold_m) % 60 == 0:
            path_snap.append(
                {
                    "bj": _bj(t),
                    "hold_min": hold_m,
                    "peak": round(peak, 4),
                    "mae": round(mae, 4),
                    "rc": round(rc, 4),
                }
            )

    # hourly OHLC from 1m
    hours = []
    by_h: dict[int, list] = {}
    for r in bars:
        t = int(float(r[0]))
        hk = (t // HOUR_MS) * HOUR_MS
        by_h.setdefault(hk, []).append(r)
    for hk, rs in sorted(by_h.items()):
        o = float(rs[0][1])
        h = max(float(x[2]) for x in rs)
        l = min(float(x[3]) for x in rs)
        c = float(rs[-1][4])
        hours.append(
            {
                "bj": _bj(hk),
                "o_rc": round((o - ENTRY_PX) / ENTRY_PX, 4),
                "h_rc": round((h - ENTRY_PX) / ENTRY_PX, 4),
                "l_rc": round((l - ENTRY_PX) / ENTRY_PX, 4),
                "c_rc": round((c - ENTRY_PX) / ENTRY_PX, 4),
                "bear": c < o,
            }
        )

    out = {
        "seed": {
            "inst": INST,
            "side": "long",
            "entry_bj": _bj(ENTRY_TS),
            "exit_bj": _bj(EXIT_TS),
            "entry_px": ENTRY_PX,
            "reason": "sl",
            "pnl": -86.4225,
            "hold_h": 18.033,
        },
        "n_bars": len(bars),
        "peak": round(peak, 4),
        "peak_bj": _bj(peak_ts),
        "peak_hold_min": (peak_ts - ENTRY_TS) / MIN_MS,
        "mae": round(mae, 4),
        "mae_bj": _bj(mae_ts),
        "mae_hold_min": (mae_ts - ENTRY_TS) / MIN_MS,
        "first_touch": first,
        "soft1_bj": _bj(soft1_ts) if soft1_ts else None,
        "sm08_would": sm08_would,
        "reclaim_after_mae3_to_m1pct": reclaim_after_mae3,
        "max_below_entry_streak_min": max_below_streak,
        "path_snap": path_snap,
        "hours": hours,
        "why_not_sm08": (
            "peak already >=1% before mae hit 8%"
            if soft1_ts and sm08_would is None
            else ("sm08 would fire" if sm08_would else "mae never 8% while peak<1%")
        ),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
