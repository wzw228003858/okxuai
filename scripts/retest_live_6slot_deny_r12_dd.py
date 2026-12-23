#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12×1y DD stats for anytime 6-slot deny ON vs OFF."""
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

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_deny_r12_dd.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_deny_r12_dd.txt"
SEED = 20260818
YEAR = 365 * bt.DAY_MS


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    deny_on = bt.load_deny()
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(12, len(cand_d))))

    report: dict = {"seed": SEED, "variants": {}}
    lines = ["随机12×1y 回撤 · 全天6仓 TP3%/SL10% cool", ""]

    for label, deny in (("ON", deny_on), ("OFF", set())):
        print(f"## deny {label}", flush=True)
        lines.append(f"## deny {label}")
        samples = []
        for i, t0 in enumerate(starts, 1):
            r = a6.simulate_6slot(
                maps, stamps, deny, cool=True, t0=t0, t1=t0 + YEAR
            )
            samples.append(r)
            row = (
                f"{i:2d} {r.get('range','')} pnl={r['pnl']:+.1f} "
                f"dd={r['dd']:.1f} min_eq={r['min_eq']:.1f} blew={r['blew']}"
            )
            print(row, flush=True)
            lines.append(row)
        dds = [s["dd"] for s in samples]
        summ = {
            "dd_max": round(max(dds), 1),
            "dd_med": round(sorted(dds)[len(dds) // 2], 1),
            "dd_min": round(min(dds), 1),
            "dd_mean": round(sum(dds) / len(dds), 1),
            "n_dd_ge90": sum(1 for x in dds if x >= 90),
            "n_dd_ge80": sum(1 for x in dds if x >= 80),
            "blew": sum(1 for s in samples if s.get("blew")),
        }
        report["variants"][label] = {"summary": summ, "samples": samples}
        sline = (
            f"  DD max={summ['dd_max']}% med={summ['dd_med']}% "
            f"mean={summ['dd_mean']}% min={summ['dd_min']}% "
            f">=80%:{summ['n_dd_ge80']}/12 >=90%:{summ['n_dd_ge90']}/12"
        )
        print(sline, flush=True)
        lines.append(sline)
        lines.append("")

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
