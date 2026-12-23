# -*- coding: utf-8 -*-
"""jan25 aave: loss buckets excluding special exits."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
SPECIAL = {
    "aave_exit",
    "wif_exit",
    "vh_exit",
    "park4_exit",
    "fade3_exit",
    "act10_exit",
    "ct_shape",
    "shallow_mae",
    "peak_stall",
    "soft_peak_mae",
    "park2_exit",
}

trades = json.loads(
    (FLOW / "F_trades_A_bj01_sm_slv06_aave_jan25.json").read_text(encoding="utf-8")
)
days = list(
    csv.DictReader(
        (FLOW / "F_overnight_A_bj01_sm_slv06_aave_jan25_daily.csv").open(
            encoding="utf-8-sig"
        )
    )
)


def is_spec(r: object) -> bool:
    return str(r or "") in SPECIAL


norm = [t for t in trades if not is_spec(t.get("reason"))]
spec = [t for t in trades if is_spec(t.get("reason"))]
print(
    "end",
    days[-1]["已实现权益"],
    "peak",
    max(float(d["权益峰值"]) for d in days),
)
print(
    f"all={len(trades)} non_spec={len(norm)} special={len(spec)} "
    f"non_spec_pnl={sum(float(t.get('pnl') or 0) for t in norm):+.1f} "
    f"special_pnl={sum(float(t.get('pnl') or 0) for t in spec):+.1f}"
)

by: dict[str, list[float]] = defaultdict(list)
for t in norm:
    by[f"{t.get('side')}|{t.get('reason')}"].append(float(t.get("pnl") or 0))
print("--- non-special by side|reason ---")
for k, pnls in sorted(by.items(), key=lambda x: sum(x[1])):
    print(f"  {k:28} n={len(pnls):3} sum={sum(pnls):+8.1f}")

losers = sorted(
    [t for t in norm if float(t.get("pnl") or 0) < 0],
    key=lambda t: float(t.get("pnl") or 0),
)
print("--- top non-special losers ---")
for t in losers[:12]:
    print(
        f"  {str(t['inst']).split('-')[0]:8} {t['side']:5} {t['reason']:18} "
        f"{float(t['pnl']):+7.1f} {t.get('entry_bj')} -> {t.get('exit_bj')}"
    )

day_pnl = {d["日期"]: float(d["当日盈亏"]) for d in days}
by_day: dict[str, list] = defaultdict(list)
for t in trades:
    by_day[str(t.get("exit_bj") or "")[:10]].append(t)
print("--- worst days (list non-special only) ---")
for day, pnl in sorted(day_pnl.items(), key=lambda x: x[1])[:6]:
    ns = [t for t in by_day.get(day, []) if not is_spec(t.get("reason"))]
    sp = [t for t in by_day.get(day, []) if is_spec(t.get("reason"))]
    print(
        f"  {day} day_pnl={pnl:+.1f}  "
        f"non_spec={sum(float(t.get('pnl') or 0) for t in ns):+.1f}(n={len(ns)})  "
        f"spec={sum(float(t.get('pnl') or 0) for t in sp):+.1f}(n={len(sp)})"
    )
    for t in sorted(ns, key=lambda z: float(z.get("pnl") or 0))[:5]:
        print(
            f"    {str(t['inst']).split('-')[0]:8} {t['side']:5} "
            f"{t['reason']:18} {float(t['pnl']):+7.1f}"
        )
