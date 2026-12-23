#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import _bt_soft_filters as sf  # noqa: E402
from _bt_soft_filters import (  # noqa: E402
    LEVER,
    build_legs,
    enrich_sessions,
    simulate,
    windows_from_days,
)


def run(panel, hours, n_win, cool: bool):
    legs, snaps = build_legs(panel, hours)
    enriched, _ = enrich_sessions(panel, legs, snaps)
    days = sorted({x["day"] for x in legs})
    wins = windows_from_days(days)
    keep_pred = (
        (lambda r: not (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4))
        if cool
        else (lambda r: True)
    )
    out = {}
    old = sf.N_WIN
    sf.N_WIN = n_win
    try:
        for w, keepd in wins.items():
            wlegs = [x for x in legs if x["day"] in keepd]
            by_ts = defaultdict(list)
            for x in wlegs:
                by_ts[x["ts"]].append(x)
            recent = []
            local = {}
            ebt = {r["ts"]: r for r in enriched}
            for ts in sorted(by_ts):
                er0 = ebt.get(ts)
                if not er0:
                    continue
                er = dict(er0)
                er["past5_sl_rate"] = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
                local[ts] = er
                recent.append(float(er0["sl_frac"]))
            r = simulate(by_ts, local, keep_pred, lever=LEVER)
            r.pop("sessions", None)
            out[w] = r
    finally:
        sf.N_WIN = old
    return out


def main() -> int:
    panel = d.load_panel()
    cfgs = [
        ("H00+01 half (now)", (0, 1), 2, False),
        ("H00+01 half + cool", (0, 1), 2, True),
        ("H01 only full 95%", (1,), 1, False),
        ("H01 only full + cool", (1,), 1, True),
        ("H00+01 EACH full 95%", (0, 1), 1, False),
        ("H00+01 EACH full + cool", (0, 1), 1, True),
    ]
    print(
        f"{'cfg':28s} {'1m':>10} {'3m':>12} {'6m':>12} {'12m':>12} {'12dd':>6} {'12sl%':>6} blew",
        flush=True,
    )
    for name, hours, nw, cool in cfgs:
        b = run(panel, hours, nw, cool)
        print(
            f"{name:28s} {b['1m']['end']:10.1f} {b['3m']['end']:12.1f} {b['6m']['end']:12.1f} "
            f"{b['12m']['end']:12.1f} {b['12m']['dd']:6.1f} {b['12m']['sl_rate']:5.1f}% {b['12m']['blew']}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
