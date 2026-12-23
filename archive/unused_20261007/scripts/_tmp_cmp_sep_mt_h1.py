# -*- coding: utf-8 -*-
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path("runs/bt_flows")
base = json.loads((FLOW / "F_trades_A_bj01_mild_thin_sep26.json").read_text(encoding="utf-8"))
h1 = json.loads((FLOW / "F_trades_A_bj01_mt_c1_h1_sep26.json").read_text(encoding="utf-8"))


def buck(tr):
    br = defaultdict(lambda: [0, 0.0])
    for t in tr:
        k = f"{t.get('side')}/{t.get('reason')}"
        br[k][0] += 1
        br[k][1] += float(t.get("pnl") or 0)
    return sorted(br.items(), key=lambda x: x[1][1])


print("=== BASE ===")
for k, v in buck(base):
    print(f"  {k}: n={v[0]} pnl={v[1]:.1f}")
print("=== c1_h1 ===")
for k, v in buck(h1):
    print(f"  {k}: n={v[0]} pnl={v[1]:.1f}")
print("=== 9/22 base ===")
for t in base:
    if str(t.get("day", "")).startswith("2026-09-22"):
        print(t.get("inst"), t.get("side"), t.get("reason"), round(float(t.get("pnl") or 0), 1))
print("=== 9/22 c1_h1 ===")
for t in h1:
    if str(t.get("day", "")).startswith("2026-09-22"):
        print(t.get("inst"), t.get("side"), t.get("reason"), round(float(t.get("pnl") or 0), 1))
