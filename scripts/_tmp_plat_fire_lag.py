# -*- coding: utf-8 -*-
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
MIN, HOUR = 60_000, 3_600_000
LEGS = [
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


def main() -> None:
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    for lab, inst, ebj, tag in LEGS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        tr = next(
            t
            for t in trades
            if t.get("inst") == inst and t.get("entry_bj") == ebj and t.get("side") == "long"
        )
        ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
        entry = float(tr["entry_px"])
        bars = load_bars(ib, inst, ets, xts)
        peak = mae = 0.0
        peak_m = None
        plat_h = None
        mae360 = None
        fire = None
        t0m = (ets // MIN) * MIN
        for t, _o, h, l, c in bars:
            if t + 59_999 < ets or t > xts:
                continue
            if h <= 0 or l <= 0 or c <= 0:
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
            if hold == 360:
                mae360 = mae
            if hold >= 360 and mae < 0.04 - 1e-15 and plat_h is None:
                plat_h = hold
            if (
                plat_h is not None
                and fire is None
                and peak >= 0.01 - 1e-15
                and peak_m is not None
                and peak_m <= 60
                and hold >= 360
                and mae >= 0.04 - 1e-15
                and rc <= -0.03 + 1e-15
            ):
                fire = hold
                print(
                    f"{tag:4} {lab} {inst.split('-')[0]:6} "
                    f"mae360={None if mae360 is None else round(mae360 * 100, 2)} "
                    f"plat={plat_h} fire={fire} lag={fire - plat_h} "
                    f"rc={rc * 100:.2f} mae={mae * 100:.2f} "
                    f"base={tr['reason']} pnl={float(tr['pnl']):.1f}"
                )
                break
        else:
            print(
                f"{tag:4} {lab} {inst.split('-')[0]:6} "
                f"mae360={None if mae360 is None else round(mae360 * 100, 2)} "
                f"plat={plat_h} NO_FIRE"
            )


if __name__ == "__main__":
    main()
