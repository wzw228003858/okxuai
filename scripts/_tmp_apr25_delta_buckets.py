# -*- coding: utf-8 -*-
import json
from pathlib import Path

FLOW = Path("runs/bt_flows")
b = json.loads((FLOW / "F_trades_A_bj01_sm_slv06_aave_apr25.json").read_text(encoding="utf-8"))
p = json.loads((FLOW / "F_trades_A_bj01_sm_slv06_pnut_apr25.json").read_text(encoding="utf-8"))


def key(t):
    return (t["inst"], t["side"], str(t["entry_bj"])[:16])


kb = {key(t): t for t in b}
kp = {key(t): t for t in p}

# AVAX direct
avax_b = next(t for t in b if "AVAX" in t["inst"] and t["entry_bj"].startswith("2025-04-13"))
avax_p = next(t for t in p if "AVAX" in t["inst"] and t["entry_bj"].startswith("2025-04-13"))
d_avax = float(avax_p["pnl"]) - float(avax_b["pnl"])

only_b = sum(float(kb[k]["pnl"]) for k in kb if k not in kp)
only_p = sum(float(kp[k]["pnl"]) for k in kp if k not in kb)
shared_d = 0.0
n_shared_chg = 0
for k in kb:
    if k not in kp:
        continue
    d = float(kp[k]["pnl"]) - float(kb[k]["pnl"])
    if abs(d) > 0.05:
        n_shared_chg += 1
    shared_d += d

print(f"trade pnl base={sum(float(t['pnl']) for t in b):.1f} pnut={sum(float(t['pnl']) for t in p):.1f}")
print(f"trade Δ={sum(float(t['pnl']) for t in p)-sum(float(t['pnl']) for t in b):.1f}")
print(f"  AVAX direct Δ={d_avax:+.2f} (base {avax_b['pnl']} -> pnut {avax_p['pnl']})")
print(f"  only_base lost pnl sum={only_b:+.1f} (SOL trail etc)")
print(f"  only_pnut new pnl sum={only_p:+.1f}")
print(f"  shared legs pnl Δ sum={shared_d:+.1f} (n_changed≈{n_shared_chg})")
print(f"  check: avax+onlyB+onlyP+shared_wo_avax...")
# shared excluding avax
shared_ex = 0.0
for k in kb:
    if k not in kp:
        continue
    if "AVAX" in k[0] and k[2].startswith("2025-04-13"):
        continue
    shared_ex += float(kp[k]["pnl"]) - float(kb[k]["pnl"])
print(f"  shared excl AVAX Δ={shared_ex:+.1f}")
print(f"  total parts={d_avax+only_b*(-1)+only_p+shared_ex:+.1f} wait only_base is lost so -only_b")
print(f"  rebuild={d_avax - only_b + only_p + shared_ex:+.1f}")
