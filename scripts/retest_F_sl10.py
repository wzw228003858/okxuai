#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F dual-hour with 10% SL — multi-window + recommend. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

OUT = ROOT / "runs" / "retest_F_sl10.json"
REC = ROOT / "runs" / "recommend_F_sl10.json"
SL = 0.10
GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [0, 1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}


def segs(days, size=30, n_seg=3):
    out = []
    for s in range(n_seg):
        lo, hi = s * size, (s + 1) * size
        if hi > len(days):
            break
        chunk = days[-hi:] if lo == 0 else days[-hi:-lo]
        r = d.run_path(chunk)
        out.append({"seg": s + 1, "range": f"{chunk[0]['day']}->{chunk[-1]['day']}", **r})
    return out


def main() -> int:
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=3))

    days = d.day_pnls(legs, GATES, 3, 2.0, sl=SL, mode="calendar")
    print("F both-hours | SL=10% | 2x/500U", flush=True)
    print(f"full {days[0]['day']} -> {days[-1]['day']} n={len(days)}", flush=True)

    windows = {}
    for n in (30, 60, 90, 180, 365):
        w = days[-n:] if len(days) > n else days
        r = d.run_path(w)
        windows[f"{n}d"] = {**r, "range": f"{w[0]['day']}->{w[-1]['day']}"}
        print(
            f"{n:>4}d pnl={r['pnl']:8.1f} dd={r['dd']:6.2f} win={r['win']:5.1f} "
            f"min={r['min_eq']:7.1f} blew={r['blew']}  {windows[f'{n}d']['range']}",
            flush=True,
        )

    seg90 = segs(days[-90:] if len(days) > 90 else days)
    print("90d segs:", flush=True)
    for s in seg90:
        print(f"  seg{s['seg']} {s['range']} pnl={s['pnl']:.1f} dd={s['dd']:.1f}", flush=True)

    report = {
        "live": False,
        "name": "F_both_hours_sl10",
        "gates": GATES,
        "top_n": 3,
        "sl": SL,
        "lever": 2.0,
        "equity0": 500.0,
        "windows": windows,
        "segments_90d": seg90,
        "full": d.run_path(days),
        "n_sl_hits_full": sum(x.get("n_sl", 0) for x in days),
        "n_sl_hits_90d": sum(x.get("n_sl", 0) for x in (days[-90:] if len(days) > 90 else days)),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    rec = {
        "name": "F_both_hours_sl10",
        "chosen": True,
        "sl": 0.10,
        "gates": GATES,
        "top_n": 3,
        "lever": 2.0,
        "equity0": 500.0,
        "entry": "BJ 00:00 + 01:00 crush_short_lose Top3 losers",
        "filters": "disp>=8%, vol>=20m, abs_ret 3%~30%, allow BTC up",
        "stop_loss": "12% price adverse → use 10% SL on each leg",
        "windows": {k: windows[k] for k in ("30d", "60d", "90d", "180d", "365d")},
        "note": "User chose 10% SL over 12% (1y survives at 10%, not at 12%). Backtest only.",
    }
    # fix typo in stop_loss text
    rec["stop_loss"] = "10% price adverse SL per leg (short: stop if high >= entry*1.10)"
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
