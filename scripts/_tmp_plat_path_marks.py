# -*- coding: utf-8 -*-
"""Path marks for plat_exit hit legs — earlier fire candidates."""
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
MIN = 60_000
HOUR = 3_600_000

KEYS = [
    ("apr25", "AVAX-USDT-SWAP", "2025-04-13 00:00:00"),
    ("nov25", "UNI-USDT-SWAP", "2025-11-19 00:00:00"),
    ("jan25", "MORPHO-USDT-SWAP", "2025-01-06 01:00:00"),
    ("feb26", "XRP-USDT-SWAP", "2026-02-10 00:00:00"),
    ("apr25", "LPT-USDT-SWAP", "2025-04-10 01:00:00"),
    ("jul26", "ZEC-USDT-SWAP", "2026-07-13 01:00:00"),
    ("dec25", "XPL-USDT-SWAP", "2025-12-10 00:00:00"),
]


def ts_ms(tr: dict, k: str) -> int:
    v = float(tr[k])
    return int(v * 1000) if v < 1e12 else int(v)


def load_bars(ib, inst: str, t0: int, t1: int):
    out = []
    for href in range((t0 // HOUR) * HOUR, (t1 // HOUR) * HOUR + HOUR, HOUR):
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                pass
    out.sort()
    return out


def analyze(bars, entry: float, ets: int, xts: int):
    peak = mae = 0.0
    peak_m = None
    plat_ok = False
    t0m = (ets // MIN) * MIN
    marks: dict = {}
    fires: dict = {}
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
        if peak >= 0.02 - 1e-15:
            break
        if hold == 360 and "at360" not in marks:
            marks["at360"] = (hold, rc, mae, peak)
        if hold >= 360 and mae < 0.03 - 1e-15:
            plat_ok = True
            if "plat" not in marks:
                marks["plat"] = (hold, rc, mae, peak)
        for name, thr in (("mae3", 0.03), ("mae4", 0.04), ("mae5", 0.05)):
            if name not in marks and mae >= thr - 1e-15:
                marks[name] = (hold, rc, mae, peak)
        if "rc3" not in marks and rc <= -0.03 + 1e-15:
            marks["rc3"] = (hold, rc, mae, peak)
        if peak < 0.01 - 1e-15 or peak_m is None or peak_m > 60 or not plat_ok:
            continue
        if hold < 360:
            continue
        for key, mthr, rthr in (
            ("v1_m5r3", 0.05, -0.03),
            ("m4r3", 0.04, -0.03),
            ("m4r25", 0.04, -0.025),
            ("m35r3", 0.035, -0.03),
            ("m5r25", 0.05, -0.025),
            ("rc3only", 0.0, -0.03),  # after plat: first rc<=-3% (any mae)
        ):
            if key in fires:
                continue
            ok_mae = mae >= mthr - 1e-15 if mthr > 0 else True
            if ok_mae and rc <= rthr + 1e-15:
                fires[key] = (hold, round(rc * 100, 2), round(mae * 100, 2), round(peak * 100, 2))
    return marks, fires, peak, peak_m, mae


def main() -> None:
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    for lab, inst, ebj in KEYS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        tr = next(
            t
            for t in trades
            if t.get("inst") == inst and t.get("entry_bj") == ebj and t.get("side") == "long"
        )
        ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
        bars = load_bars(ib, inst, ets, xts)
        marks, fires, peak, peak_m, mae = analyze(bars, float(tr["entry_px"]), ets, xts)
        hold_tot = (xts - ets) // MIN + 1
        print(
            f"\n{lab} {inst.split('-')[0]} base={tr['reason']} "
            f"pnl={float(tr['pnl']):+.1f} hold={hold_tot}m"
        )
        print(f"  peak={peak * 100:.2f}%@{peak_m} final_mae={mae * 100:.2f}%")
        for k in ("at360", "plat", "mae3", "mae4", "mae5", "rc3"):
            if k in marks:
                h, rc, m, p = marks[k]
                print(
                    f"  {k}: hold={h} rc={rc * 100:.2f}% mae={m * 100:.2f}% peak={p * 100:.2f}%"
                )
        for k, v in fires.items():
            print(f"  fire_{k}: hold={v[0]} rc={v[1]}% mae={v[2]}% peak={v[3]}%")


if __name__ == "__main__":
    main()
