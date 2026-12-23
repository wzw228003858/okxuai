#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12×1y: no-TP vs TP 3/5/8% on live samehour."""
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

OUT = ROOT / "runs" / "bt_flows" / "random_12_live_tp.json"
TXT = ROOT / "runs" / "bt_flows" / "random_12_live_tp.txt"
SEED = 20260818
N = 12
YEAR = 365 * bt.DAY_MS
LEVELS = (("none", None), ("3%", 0.03), ("5%", 0.05), ("8%", 0.08))


def main() -> int:
    bt.N_WIN = 2
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    sess = hold.build_sessions_hold(panel, deny, hold_h=None)
    t_min, t_max = sess[0].ts, sess[-1].ts
    cand = [s.ts for s in sess if t_min <= s.ts <= t_max - YEAR]
    starts = sorted(random.Random(SEED).sample(cand, N))

    report = {"seed": SEED, "n": N, "variants": {}}
    lines = [
        f"随机{N}×1y 止盈对比 seed={SEED} 现网同点~24h SL10% 复利",
        "",
    ]

    for label, tpv in LEVELS:
        print(f"## {label}", flush=True)
        lines.append(f"## {label}")
        samples = []
        for i, t0 in enumerate(starts, 1):
            w = [s for s in sess if t0 <= s.ts < t0 + YEAR]
            if len(w) < 40:
                continue
            r = tp.simulate_tp(w, maps, tp=tpv, cool=True)
            r.pop("legs", None)
            samples.append(r)
            row = (
                f"{i:2d} {w[0].day}->{w[-1].day} "
                f"pnl={r['pnl']:+.1f} eq={r['equity_end']:.1f} "
                f"dd={r['dd']:.1f} blew={r['blew']}"
            )
            print(row, flush=True)
            lines.append(row)
        pnls = [s["pnl"] for s in samples]
        summ = {
            "n": len(samples),
            "pos": sum(1 for p in pnls if p > 0),
            "blew": sum(1 for s in samples if s["blew"]),
            "med": round(sorted(pnls)[len(pnls) // 2], 1),
            "mean": round(sum(pnls) / len(pnls), 1),
            "min": round(min(pnls), 1),
            "max": round(max(pnls), 1),
        }
        print(f"  summary {summ}", flush=True)
        lines.append(f"  summary {summ}")
        lines.append("")
        report["variants"][label] = {"summary": summ, "samples": samples}

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
