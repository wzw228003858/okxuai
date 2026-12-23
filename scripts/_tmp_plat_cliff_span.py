# -*- coding: utf-8 -*-
"""mae3→mae4 span：CAP+MOVE 有、连环腿没有的形状。"""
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
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_dood"
MIN, HOUR = 60_000, 3_600_000
BJ = timezone(timedelta(hours=8))

SEED = (
    "seed",
    "CAP-USDT-SWAP",
    0.09976,
    int(datetime(2026, 10, 27, 1, 0, 0, tzinfo=BJ).timestamp() * 1000),
    int(datetime(2026, 10, 27, 8, 27, 6, tzinfo=BJ).timestamp() * 1000),
    "seed",
)
TRADES = [
    ("jan25", "MORPHO-USDT-SWAP", "2025-01-06 01:00:00", "lose"),
    ("apr25", "LPT-USDT-SWAP", "2025-04-10 01:00:00", "lose"),
    ("apr25", "AVAX-USDT-SWAP", "2025-04-13 00:00:00", "lose"),
    ("jun25", "MOVE-USDT-SWAP", "2025-06-25 00:00:00", "save"),
    ("jul25", "OP-USDT-SWAP", "2025-07-23 00:00:00", "save"),
    ("nov25", "UNI-USDT-SWAP", "2025-11-19 00:00:00", "save"),
    ("dec25", "XPL-USDT-SWAP", "2025-12-10 00:00:00", "lose"),
    ("feb26", "XRP-USDT-SWAP", "2026-02-10 00:00:00", "save"),
    ("jul26", "ZEC-USDT-SWAP", "2026-07-13 01:00:00", "save"),
    ("aug26", "ADA-USDT-SWAP", "2026-08-07 00:00:00", "save"),
]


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


def analyze(bars, entry, ets, xts):
    peak = mae = 0.0
    peak_m = None
    plat_h = h3 = h4 = fire = None
    saw3 = False
    reclaim_after3 = False
    below2_after3 = 0
    t0m = (ets // MIN) * MIN
    for t, _o, h, l, c in bars:
        if t + 59_999 < ets or t > xts:
            continue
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
        if peak >= 0.02 - 1e-15:
            break
        if hold >= 360 and mae < 0.04 - 1e-15 and plat_h is None:
            plat_h = hold
        if h3 is None and mae >= 0.03 - 1e-15:
            h3 = hold
            saw3 = True
        if h4 is None and mae >= 0.04 - 1e-15:
            h4 = hold
        if saw3:
            if rc <= -0.02 + 1e-15:
                below2_after3 += 1
            if rc > -0.02 + 1e-15:
                reclaim_after3 = True
        if (
            fire is None
            and plat_h is not None
            and peak >= 0.01 - 1e-15
            and peak_m is not None
            and peak_m <= 60
            and hold >= 360
            and mae >= 0.04 - 1e-15
            and rc <= -0.03 + 1e-15
        ):
            fire = hold
    red60 = tot60 = 0
    if fire is not None:
        for t, _o, h, l, c in bars:
            if t + 59_999 < ets or t > xts:
                continue
            hold = (t - t0m) // MIN + 1
            if hold < fire - 59 or hold > fire:
                continue
            if c <= 0 or entry <= 0:
                continue
            tot60 += 1
            if (c - entry) / entry < 0:
                red60 += 1
    return {
        "plat_h": plat_h,
        "h3": h3,
        "h4": h4,
        "fire": fire,
        "span34": None if h3 is None or h4 is None else h4 - h3,
        "span3f": None if h3 is None or fire is None else fire - h3,
        "lag": None if plat_h is None or fire is None else fire - plat_h,
        "reclaim3": reclaim_after3,
        "below2n": below2_after3,
        "red60": None if tot60 == 0 else round(red60 / tot60, 2),
    }


def main() -> None:
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    ensure_candles("CAP-USDT-SWAP", "1m", refresh_tip=True, limit=5000, min_bars=1, seed_months=0)

    lab, inst, entry, ets, xts, tag = SEED
    merged = load_stored_candles(inst, "1m") or []
    bars = [
        (int(float(r[0])), *map(float, r[1:5]))
        for r in merged
        if ets - 10 * MIN <= int(float(r[0])) <= xts + 10 * MIN
    ]
    bars.sort()
    m = analyze(bars, entry, ets, xts)
    print(
        f"{tag:4} {lab:5} CAP    "
        f"h3={m['h3']} h4={m['h4']} fire={m['fire']} "
        f"span34={m['span34']} span3f={m['span3f']} lag={m['lag']} "
        f"reclaim3={m['reclaim3']} below2n={m['below2n']} red60={m['red60']}"
    )

    for lab, inst, ebj, tag in TRADES:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        tr = next(
            t
            for t in trades
            if t.get("inst") == inst and t.get("entry_bj") == ebj and t.get("side") == "long"
        )
        ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
        m = analyze(load_bars(ib, inst, ets, xts), float(tr["entry_px"]), ets, xts)
        print(
            f"{tag:4} {lab:5} {inst.split('-')[0]:6} base={tr['reason']:16} "
            f"h3={m['h3']} h4={m['h4']} fire={m['fire']} "
            f"span34={m['span34']} span3f={m['span3f']} lag={m['lag']} "
            f"reclaim3={m['reclaim3']} below2n={m['below2n']} red60={m['red60']} "
            f"pnl={float(tr['pnl']):.1f}"
        )


if __name__ == "__main__":
    main()
