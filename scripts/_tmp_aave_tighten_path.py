# -*- coding: utf-8 -*-
"""Compare AAVE save vs 3 miskills path features for tighten."""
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

CASES = [
    ("AAVE", "AAVE-USDT-SWAP", "2025-01-20 01:00:00", 341.88584572, "save"),
    ("LINK", "LINK-USDT-SWAP", "2025-01-20 01:00:00", 26.15647513, "save"),
    ("PENGU", "PENGU-USDT-SWAP", "2025-04-26 01:00:00", None, "mis"),
    ("LIGHT", "LIGHT-USDT-SWAP", "2025-12-18 00:00:00", None, "mis"),
    ("RAVE", "RAVE-USDT-SWAP", "2026-08-09 00:00:00", None, "mis"),
]


def bj_ms(s: str) -> int:
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def load_px(lab_inst_entry):
    # pull entry_px from wifseed trades
    FLOW = ROOT / "runs" / "bt_flows"
    for p in FLOW.glob("F_trades_A_bj01_sm_slv06_wifseed_*.json"):
        for t in json.loads(p.read_text(encoding="utf-8")):
            if t.get("inst") == lab_inst_entry[1] and t.get("entry_bj") == lab_inst_entry[2]:
                return float(t["entry_px"]), int(float(t["exit_ts"]) if float(t["exit_ts"]) > 1e12 else float(t["exit_ts"]) * 1000)
    return None, None


def feat(ib, inst, entry_bj, entry_px, exit_ms):
    em = bj_ms(entry_bj) // MIN * MIN
    by = {}
    href = (em // HOUR) * HOUR
    while href <= (exit_ms // HOUR) * HOUR:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                pass
        href += HOUR
    peak = mae = 0.0
    peak_ts = None
    mae_before_dump = 0.0
    dump_ts = None
    fire_ts = None
    rc_m1_to_m5 = None
    soft_peak_hold = None
    tt = em
    while tt <= exit_ms:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        if fav > peak:
            peak = fav
            peak_ts = tt
            if soft_peak_hold is None and peak >= 0.01:
                soft_peak_hold = (tt - em) // MIN + 1
        mae = max(mae, adv)
        if dump_ts is None:
            mae_before_dump = mae
            if rc <= -0.01:
                dump_ts = tt
        if dump_ts and fire_ts is None and rc <= -0.05:
            fire_ts = tt
            rc_m1_to_m5 = (fire_ts - dump_ts) // MIN + 1
            break
        tt += MIN
    # mae at hold 180 / 240
    def mae_at(m):
        mx = 0.0
        for i in range(m):
            g = by.get(em + i * MIN)
            if g and g[0] > 0:
                mx = max(mx, (entry_px - g[2]) / entry_px)
        return mx

    return {
        "peak_pct": round(peak * 100, 3),
        "soft_peak_hold_m": soft_peak_hold,
        "mae_before_dump_pct": round(mae_before_dump * 100, 3),
        "dump_hold_m": (dump_ts - em) // MIN + 1 if dump_ts else None,
        "fire_hold_m": (fire_ts - em) // MIN + 1 if fire_ts else None,
        "mins_-1_to_-5": rc_m1_to_m5,
        "mae_at_180_pct": round(mae_at(180) * 100, 3),
        "mae_at_240_pct": round(mae_at(240) * 100, 3),
        "peak_bj": datetime.fromtimestamp(peak_ts / 1000, tz=BJ).strftime("%H:%M") if peak_ts else None,
    }


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    for name, inst, entry_bj, px, tag in CASES:
        if px is None:
            px, xt = load_px((name, inst, entry_bj))
        else:
            _, xt = load_px((name, inst, entry_bj))
        if not px or not xt:
            print(name, "MISSING")
            continue
        f = feat(ib, inst, entry_bj, px, xt)
        print(f"{tag:4s} {name:6s}", f)


if __name__ == "__main__":
    main()
