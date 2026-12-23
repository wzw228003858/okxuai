#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""3% TP × leverage sweep — live samehour, compound, cool+shadow."""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402
import retest_live_tp_mae_study as tp  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_tp3_leverage.json"
TXT = ROOT / "runs" / "bt_flows" / "live_tp3_leverage.txt"
TP = 0.03
LEVERS = (1.0, 2.0, 3.0, 5.0, 8.0, 10.0)
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS


def main() -> int:
    bt.N_WIN = 2
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    sess = hold.build_sessions_hold(panel, deny, hold_h=None)
    t_min, t_max = sess[0].ts, sess[-1].ts
    starts = sorted(
        random.Random(SEED).sample(
            [s.ts for s in sess if t_min <= s.ts <= t_max - YEAR], N_RAND
        )
    )

    report = {"tp": TP, "sizing": "COMPOUND eq*0.95/2", "levers": {}}
    lines = [
        "3%止盈 × 杠杆 · 现网同点~24h SL10% 复利 cool+shadow",
        "保证金仍按权益比例，杠杆只放大名义仓位",
        "",
        f"{'lev':>5} {'1y_pnl':>12} {'1y_eq':>10} {'1y_dd':>7} "
        f"{'r12_pos':>7} {'r12_med':>10} {'r12_mean':>10} {'r12_min':>10}",
    ]
    print(lines[-1], flush=True)

    for lev in LEVERS:
        # last 1y
        cut = sess[-1].ts - YEAR
        w1 = [s for s in sess if s.ts >= cut] or sess
        y = tp.simulate_tp(w1, maps, tp=TP, cool=True, lever=lev)
        y.pop("legs", None)

        samples = []
        for t0 in starts:
            w = [s for s in sess if t0 <= s.ts < t0 + YEAR]
            if len(w) < 40:
                continue
            r = tp.simulate_tp(w, maps, tp=TP, cool=True, lever=lev)
            r.pop("legs", None)
            samples.append(r)
        pnls = [s["pnl"] for s in samples]
        summ = {
            "pos": sum(1 for p in pnls if p > 0),
            "n": len(samples),
            "med": round(sorted(pnls)[len(pnls) // 2], 1) if pnls else 0,
            "mean": round(sum(pnls) / len(pnls), 1) if pnls else 0,
            "min": round(min(pnls), 1) if pnls else 0,
            "max": round(max(pnls), 1) if pnls else 0,
            "blew": sum(1 for s in samples if s.get("blew")),
        }
        report["levers"][str(lev)] = {"last_1y": y, "random12": summ}
        row = (
            f"{lev:5.1f} {y['pnl']:+12.1f} {y['equity_end']:10.1f} {y['dd']:7.1f} "
            f"{summ['pos']:3d}/{summ['n']:<3d} {summ['med']:+10.1f} "
            f"{summ['mean']:+10.1f} {summ['min']:+10.1f}"
        )
        print(row, flush=True)
        lines.append(row)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
