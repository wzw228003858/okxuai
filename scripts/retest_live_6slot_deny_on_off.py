#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Anytime 6-slot: deny ON vs OFF."""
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

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_deny_on_off.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_deny_on_off.txt"
SEED = 20260818
YEAR = 365 * bt.DAY_MS


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    deny_on = bt.load_deny()
    deny_off: set[str] = set()
    print(
        f"insts={len(panel)} deny_on={len(deny_on)} hours={len(stamps)}",
        flush=True,
    )

    windows = [("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365)]
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(12, len(cand_d))))

    hdr = (
        f"{'deny':>8} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>12} "
        f"{'1y_dd':>7} {'ent1y':>6} {'r12+':>6} {'r12med':>10}"
    )
    print(hdr, flush=True)
    lines = ["全天6仓 TP3%/SL10% cool · deny ON vs OFF", "", hdr]
    report: dict = {"seed": SEED, "variants": {}}

    for label, deny in (("ON", deny_on), ("OFF", deny_off)):
        block = {}
        for lab, days in windows:
            t0 = last - days * bt.DAY_MS
            block[lab] = a6.simulate_6slot(
                maps, stamps, deny, cool=True, t0=t0, t1=last + 1
            )
        samples = [
            a6.simulate_6slot(maps, stamps, deny, cool=True, t0=t0, t1=t0 + YEAR)
            for t0 in starts
        ]
        pnls = [s["pnl"] for s in samples]
        summ = {
            "n": len(samples),
            "pos": sum(1 for p in pnls if p > 0),
            "med": round(sorted(pnls)[len(pnls) // 2], 1),
            "mean": round(sum(pnls) / len(pnls), 1),
            "min": round(min(pnls), 1),
            "max": round(max(pnls), 1),
            "blew": sum(1 for s in samples if s.get("blew")),
        }
        report["variants"][label] = {"windows": block, "random12": summ}
        row = (
            f"{label:>8} {block['1m']['pnl']:+10.1f} {block['3m']['pnl']:+10.1f} "
            f"{block['6m']['pnl']:+10.1f} {block['1y']['pnl']:+12.1f} "
            f"{block['1y']['dd']:7.1f} {block['1y']['n_enter']:6d} "
            f"{summ['pos']:2d}/{summ['n']} {summ['med']:+10.1f}"
        )
        print(row, flush=True)
        lines.append(row)
        detail = (
            f"  1y tp={block['1y']['n_tp']} sl={block['1y']['n_sl']} "
            f"maxhold={block['1y']['n_maxhold']} cool={block['1y']['n_skip_cool']} "
            f"r12 mean={summ['mean']} min={summ['min']} max={summ['max']} blew={summ['blew']}"
        )
        print(detail, flush=True)
        lines.append(detail)

    on_m = report["variants"]["ON"]["random12"]["med"]
    off_m = report["variants"]["OFF"]["random12"]["med"]
    verdict = (
        f"random12 med OFF/ON = {off_m}/{on_m} "
        f"({'+' if off_m >= on_m else ''}{round(off_m - on_m, 1)})"
    )
    print(verdict, flush=True)
    lines.append("")
    lines.append(verdict)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
