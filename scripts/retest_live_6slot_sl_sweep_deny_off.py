#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SL sweep under anytime 6-slot + deny OFF + TP3% (current live)."""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_sl_sweep_deny_off.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_sl_sweep_deny_off.txt"

TP = 0.03
SL_LEVELS = (0.03, 0.05, 0.08, 0.10, 0.12, 0.15, 0.20, 0.99)  # 0.99 ≈ no SL
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    deny: set[str] = set()  # OFF
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))

    print(
        f"6slot denyOFF TP{int(TP*100)}% | insts={len(panel)} hours={len(stamps)}",
        flush=True,
    )
    hdr = (
        f"{'sl':>6} {'1y_pnl':>14} {'1y_dd':>7} {'ent':>6} "
        f"{'r12+':>6} {'r12med':>12} {'r12_ddmax':>9} {'r12_ddmed':>9}"
    )
    print(hdr, flush=True)
    lines = [
        "全天6仓 · deny OFF · TP3% · cool · 止损扫描",
        "SL=99% 近似无止损",
        hdr,
        "",
    ]
    report = {"tp": TP, "deny": False, "seed": SEED, "levels": {}}

    for sl in SL_LEVELS:
        label = "none" if sl >= 0.5 else f"{int(round(sl * 100))}%"
        t0 = last - YEAR
        y = a6.simulate_6slot(
            maps, stamps, deny, cool=True, t0=t0, t1=last + 1, tp=TP, sl=sl
        )
        samples = [
            a6.simulate_6slot(
                maps, stamps, deny, cool=True, t0=t0s, t1=t0s + YEAR, tp=TP, sl=sl
            )
            for t0s in starts
        ]
        pnls = [s["pnl"] for s in samples]
        dds = [s["dd"] for s in samples]
        summ = {
            "n": len(samples),
            "pos": sum(1 for p in pnls if p > 0),
            "blew": sum(1 for s in samples if s.get("blew")),
            "med": round(sorted(pnls)[len(pnls) // 2], 1),
            "mean": round(sum(pnls) / len(pnls), 1),
            "min": round(min(pnls), 1),
            "max": round(max(pnls), 1),
            "dd_max": round(max(dds), 1),
            "dd_med": round(sorted(dds)[len(dds) // 2], 1),
            "dd_mean": round(sum(dds) / len(dds), 1),
        }
        report["levels"][label] = {"last_1y": y, "random12": summ}
        row = (
            f"{label:>6} {y['pnl']:+14.1f} {y['dd']:7.1f} {y['n_enter']:6d} "
            f"{summ['pos']:2d}/{summ['n']} {summ['med']:+12.1f} "
            f"{summ['dd_max']:8.1f}% {summ['dd_med']:8.1f}%"
        )
        print(row, flush=True)
        lines.append(row)

    by_pos = sorted(
        report["levels"].items(),
        key=lambda kv: (kv[1]["random12"]["pos"], kv[1]["random12"]["med"]),
        reverse=True,
    )
    by_1y = max(report["levels"].items(), key=lambda kv: kv[1]["last_1y"]["pnl"])
    # prefer high pos, then med, but penalize if dd_max absurdly and blew
    verdict = (
        f"random12 best (pos,med): {by_pos[0][0]} "
        f"pos={by_pos[0][1]['random12']['pos']}/12 med={by_pos[0][1]['random12']['med']} "
        f"dd_max={by_pos[0][1]['random12']['dd_max']}%; "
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
