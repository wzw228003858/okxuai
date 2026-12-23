# -*- coding: utf-8 -*-
"""Explain fire_hold max=120: what late fires we skip (miskill vs save)."""
from __future__ import annotations

import json
from pathlib import Path

hits = json.loads(
    Path("runs/bt_flows/F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(
        encoding="utf-8"
    )
)["all_hits"]


def keep(h, dmin=5, fmin=80, fmax=9999):
    d = int(h.get("dump_hold_m") or 0)
    f = int(h.get("fire_hold_m") or 0)
    return d >= dmin and fmin <= f <= fmax


wide = [h for h in hits if keep(h, fmax=9999)]
tight = [h for h in hits if keep(h, fmax=120)]
late_only = [h for h in wide if h not in tight and int(h.get("fire_hold_m") or 0) > 120]

print("dump>=5 fire>=80 (no max):", len(wide))
print(
    "  miskill",
    sum(1 for h in wide if h["tag"] == "miskill"),
    "saved",
    sum(1 for h in wide if h["tag"] != "miskill"),
)
print("same + fire<=120:", len(tight))
print(
    "  miskill",
    sum(1 for h in tight if h["tag"] == "miskill"),
    "saved",
    sum(1 for h in tight if h["tag"] != "miskill"),
)
print("--- fired AFTER 120m (cut by fmax=120) ---")
for h in sorted(late_only, key=lambda x: int(x.get("fire_hold_m") or 0)):
    print(
        f"  {h['lab']} {h['sym']:8} fire@{h.get('fire_hold_m')}m "
        f"pnl={h['base_pnl']:+.1f} {h['tag']} base={h['base_reason']}"
    )
print(
    "\nNote: rule only acts when hold in [80,120] AND close adv>=5%. "
    "After 120m this knife never fires; trade continues under other exits."
)
