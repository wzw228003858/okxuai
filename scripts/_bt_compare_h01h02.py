#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare H00+01 vs H01+02 (live parity 5x SL10%), +/- cool."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
from _bt_soft_filters import (  # noqa: E402
    EQ0,
    LEVER,
    SL,
    build_legs,
    enrich_sessions,
    simulate,
    windows_from_days,
)

OUT = ROOT / "runs" / "bt_flows" / "compare_h00h01_vs_h01h02.json"


def run_cfg(panel, hours, *, use_cool: bool):
    legs, snaps = build_legs(panel, hours)
    enriched, _ = enrich_sessions(panel, legs, snaps)
    days = sorted({x["day"] for x in legs})
    wins = windows_from_days(days)
    keep_pred = (
        (
            lambda r: not (
                r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4
            )
        )
        if use_cool
        else (lambda r: True)
    )
    out = {}
    for wname, keepd in wins.items():
        wlegs = [x for x in legs if x["day"] in keepd]
        by_ts = defaultdict(list)
        for x in wlegs:
            by_ts[x["ts"]].append(x)
        recent_sl = []
        local = {}
        ebt = {r["ts"]: r for r in enriched}
        for ts in sorted(by_ts):
            er0 = ebt.get(ts)
            if er0 is None:
                continue
            er = dict(er0)
            er["past5_sl_rate"] = (sum(recent_sl[-5:]) / 5) if len(recent_sl) >= 5 else None
            local[ts] = er
            recent_sl.append(float(er0["sl_frac"]))
        r = simulate(by_ts, local, keep_pred, lever=LEVER)
        r.pop("sessions", None)
        out[wname] = r
        out[wname]["range"] = f"{min(keepd)}->{max(keepd)}" if keepd else "-"
        out[wname]["n_days"] = len(keepd)
    return out


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    configs = [
        ("H00+01", (0, 1), False),
        ("H00+01+cool", (0, 1), True),
        ("H01+02", (1, 2), False),
        ("H01+02+cool", (1, 2), True),
        ("H02+03", (2, 3), False),
        ("H01_only", (1,), False),
        ("H02_only", (2,), False),
    ]
    report = {
        "equity0": EQ0,
        "lever": LEVER,
        "sl": SL,
        "note": "live parity equity*0.95/n_hours; dual-hour may overlap",
        "results": {},
    }
    print(
        f"{'cfg':14s} {'1m_end':>12} {'1m_dd':>7} {'3m_end':>12} {'3m_dd':>7} "
        f"{'6m_end':>12} {'6m_dd':>7} {'12m_end':>12} {'12m_dd':>7} {'12m_sl%':>7} {'blew':>5}",
        flush=True,
    )
    for name, hours, cool in configs:
        # N_WIN in simulate uses constant 2 from module - need to patch for single hour
        import _bt_soft_filters as sf

        old = sf.N_WIN
        sf.N_WIN = max(1, len(hours))
        try:
            block = run_cfg(panel, hours, use_cool=cool)
        finally:
            sf.N_WIN = old
        report["results"][name] = {"hours": list(hours), "cool": cool, **block}
        b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
        print(
            f"{name:14s} {b1['end']:12.1f} {b1['dd']:7.1f} {b3['end']:12.1f} {b3['dd']:7.1f} "
            f"{b6['end']:12.1f} {b6['dd']:7.1f} {b12['end']:12.1f} {b12['dd']:7.1f} "
            f"{b12['sl_rate']:6.1f}% {str(b12['blew']):>5}",
            flush=True,
        )
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
