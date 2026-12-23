# -*- coding: utf-8 -*-
"""Counterfactual: 1/6 PIEVERSE+PUMP long if no div_exit (baseline SL/trail/peak_stall)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
SL = 0.10
TRAIL_ARM = 0.03
TRAIL_GAP = 0.005
PS_MIN = 60.0  # minutes
PS_CAP = 0.01

LEGS = [
    {
        "inst": "PIEVERSE-USDT-SWAP",
        "entry_ts": 1767628800000,
        "entry_px": 0.85311605,
        "div_exit_ts": 1767630840000,
        "div_exit_px": 0.8225,
        "div_pnl": -52.4223,
        "margin": 267.5472,
    },
    {
        "inst": "PUMP-USDT-SWAP",
        "entry_ts": 1767628800000,
        "entry_px": 0.00234916,
        "div_exit_ts": 1767631560000,
        "div_exit_px": 0.002268,
        "div_pnl": -50.6304,
        "margin": 267.5472,
    },
]


def _bars(inst: str, t0: int, t1: int) -> list[dict]:
    # disk already filled by BT; no HTTP needed for this window
    raw = load_stored_candles(inst, "1m")
    out = []
    for r in raw:
        ts = int(r[0])
        if ts < t0 or ts > t1:
            continue
        out.append(
            {
                "ts": ts,
                "o": float(r[1]),
                "h": float(r[2]),
                "l": float(r[3]),
                "c": float(r[4]),
            }
        )
    out.sort(key=lambda x: x["ts"])
    if len(out) < 30:
        ensure_candles(inst, "1m", limit=5000, refresh_tip=False)
        raw = load_stored_candles(inst, "1m")
        out = []
        for r in raw:
            ts = int(r[0])
            if ts < t0 or ts > t1:
                continue
            out.append(
                {
                    "ts": ts,
                    "o": float(r[1]),
                    "h": float(r[2]),
                    "l": float(r[3]),
                    "c": float(r[4]),
                }
            )
        out.sort(key=lambda x: x["ts"])
    return out


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=BJ).strftime("%m-%d %H:%M")


def simulate(leg: dict, horizon_h: int = 72) -> None:
    inst = leg["inst"]
    ep = leg["entry_px"]
    t0 = leg["entry_ts"]
    t1 = t0 + horizon_h * 3600_000
    bars = _bars(inst, t0, t1)
    print(f"\n=== {inst} entry={ep} @{_bj(t0)}  bars={len(bars)} ===")
    print(
        f"  actual div_exit @{_bj(leg['div_exit_ts'])} px={leg['div_exit_px']} "
        f"ret={(leg['div_exit_px']/ep-1):+.2%} pnl={leg['div_pnl']:+.1f}"
    )

    peak = ep
    armed = False
    floor = None
    hit = None
    # also track MFE/MAE if held to various points
    mfe = 0.0
    mae = 0.0
    for b in bars:
        # long: update peak on high
        if b["h"] > peak:
            peak = b["h"]
        ret_hi = peak / ep - 1.0
        ret_lo = b["l"] / ep - 1.0
        ret_c = b["c"] / ep - 1.0
        mfe = max(mfe, ret_hi)
        mae = min(mae, ret_lo)

        hold_min = (b["ts"] - t0) / 60_000.0

        # SL on low
        sl_px = ep * (1.0 - SL)
        if b["l"] <= sl_px:
            # fill at sl or open if gap
            fill = min(b["o"], sl_px) if b["o"] <= sl_px else sl_px
            hit = ("sl", b["ts"], fill, fill / ep - 1.0, hold_min)
            break

        # trail
        if ret_hi >= TRAIL_ARM:
            armed = True
            floor = peak * (1.0 - TRAIL_GAP)
        if armed and floor is not None and b["l"] <= floor:
            fill = min(b["o"], floor) if b["o"] <= floor else floor
            hit = ("trail", b["ts"], fill, fill / ep - 1.0, hold_min)
            break

        # peak_stall: held >=60m, peak<1%, still red on close
        if hold_min >= PS_MIN and ret_hi < PS_CAP and ret_c < 0:
            hit = ("peak_stall", b["ts"], b["c"], ret_c, hold_min)
            break

    if hit is None:
        # end of horizon
        last = bars[-1]
        hit = ("horizon", last["ts"], last["c"], last["c"] / ep - 1.0, (last["ts"] - t0) / 60_000.0)

    reason, ts, px, ret, hold_min = hit
    pnl = leg["margin"] * 5.0 * ret  # lv=5 from earlier trade dump? check - margin*lv*ret
    # actual: pnl/margin/ret: -52.42/267.55/-0.035887 => pnl = margin * ret * ? 
    # -52.42 / 267.55 / -0.035887 = 5.46 ≈ notional/margin = leverage ~5
    lev = abs(leg["div_pnl"] / (leg["margin"] * (leg["div_exit_px"] / ep - 1)))
    pnl = leg["margin"] * lev * ret

    print(f"  counterfactual -> {reason} @{_bj(ts)} px={px} ret={ret:+.2%} hold={hold_min:.0f}m pnl≈{pnl:+.1f}")
    print(f"  path MFE={mfe:+.2%} MAE={mae:+.2%} (until exit) lev≈{lev:.2f}")

    # also: if ONLY no div, what at +1h, +4h, +24h marks
    for label, mins in [("div时刻", (leg["div_exit_ts"] - t0) / 60000), ("+1h", 60), ("+4h", 240), ("+24h", 1440), ("+48h", 2880)]:
        target = t0 + int(mins * 60_000)
        # last bar <= target
        cand = [b for b in bars if b["ts"] <= target]
        if not cand:
            continue
        b = cand[-1]
        # MFE to this point
        hh = max(x["h"] for x in cand)
        ll = min(x["l"] for x in cand)
        print(
            f"  mark {label:6} @{_bj(b['ts'])} c_ret={b['c']/ep-1:+.2%} "
            f"MFE={hh/ep-1:+.2%} MAE={ll/ep-1:+.2%}"
        )


def main() -> None:
    for leg in LEGS:
        simulate(leg)


if __name__ == "__main__":
    main()
