#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SL sweep with fixed TP=3% — live samehour, compound, cool+shadow.

NO look-ahead. Reports last 1y + random 12×1y (seed fixed).
"""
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
import retest_live_tp_mae_study as tpmod  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_sl_sweep_tp3.json"
TXT = ROOT / "runs" / "bt_flows" / "live_sl_sweep_tp3.txt"

TP = 0.03
# price SL fractions for short (adverse)
SL_LEVELS = (0.03, 0.05, 0.08, 0.10, 0.12, 0.15, 0.20, None)  # None = no SL
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS


def run_one(sessions, maps, *, sl, tp_pct, lever=bt.LEVER):
    old = tpmod.SL
    tpmod.SL = 0.99 if sl is None else float(sl)  # 99% ≈ no practical SL on 1H path
    try:
        r = tpmod.simulate_tp(sessions, maps, tp=tp_pct, cool=True, lever=lever)
    finally:
        tpmod.SL = old
    r.pop("legs", None)
    return r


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
    cut = sess[-1].ts - YEAR
    w1y = [s for s in sess if s.ts >= cut] or sess

    report = {
        "tp": TP,
        "seed": SEED,
        "sizing": "COMPOUND eq*0.95/2 cool+shadow",
        "lookahead": False,
        "levels": {},
    }
    hdr = (
        f"{'sl':>6} {'1y_pnl':>12} {'1y_dd':>7} "
        f"{'r12_pos':>7} {'r12_med':>10} {'r12_mean':>10} {'r12_min':>10} blew12"
    )
    lines = [
        "止损扫描 · 固定币价TP=3% · 现网同点~24h 复利",
        "SL=none 用 99% 近似无止损",
        hdr,
        "",
    ]
    print(hdr, flush=True)

    for sl in SL_LEVELS:
        label = "none" if sl is None else f"{int(sl * 100)}%"
        y = run_one(w1y, maps, sl=sl, tp_pct=TP)
        samples = []
        for t0 in starts:
            w = [s for s in sess if t0 <= s.ts < t0 + YEAR]
            if len(w) < 40:
                continue
            samples.append(run_one(w, maps, sl=sl, tp_pct=TP))
        pnls = [s["pnl"] for s in samples]
        summ = {
            "n": len(samples),
            "pos": sum(1 for p in pnls if p > 0),
            "blew": sum(1 for s in samples if s.get("blew")),
            "med": round(sorted(pnls)[len(pnls) // 2], 1) if pnls else 0,
            "mean": round(sum(pnls) / len(pnls), 1) if pnls else 0,
            "min": round(min(pnls), 1) if pnls else 0,
            "max": round(max(pnls), 1) if pnls else 0,
        }
        report["levels"][label] = {"last_1y": y, "random12": summ}
        row = (
            f"{label:>6} {y['pnl']:+12.1f} {y['dd']:7.1f} "
            f"{summ['pos']:3d}/{summ['n']:<3d} {summ['med']:+10.1f} "
            f"{summ['mean']:+10.1f} {summ['min']:+10.1f} {summ['blew']}"
        )
        print(row, flush=True)
        lines.append(row)

    by_pos = sorted(
        report["levels"].items(),
        key=lambda kv: (kv[1]["random12"]["pos"], kv[1]["random12"]["med"]),
        reverse=True,
    )
    by_1y = max(report["levels"].items(), key=lambda kv: kv[1]["last_1y"]["pnl"])
    verdict = (
        f"random12 best by (pos, med): {by_pos[0][0]} "
        f"pos={by_pos[0][1]['random12']['pos']}/12 med={by_pos[0][1]['random12']['med']}; "
        f"last1y peak: {by_1y[0]} pnl={by_1y[1]['last_1y']['pnl']}"
    )
    print(verdict, flush=True)
    lines.append("")
    lines.append(verdict)
    report["verdict"] = verdict

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
