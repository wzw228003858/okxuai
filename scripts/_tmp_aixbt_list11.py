# -*- coding: utf-8 -*-
import json
from pathlib import Path

hits = json.loads(
    Path("runs/bt_flows/F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(
        encoding="utf-8"
    )
)["all_hits"]
rows = [
    h
    for h in hits
    if int(h.get("dump_hold_m") or 0) >= 5 and int(h.get("fire_hold_m") or 0) >= 80
]
rows.sort(key=lambda h: int(h.get("fire_hold_m") or 0))
mis = sum(1 for h in rows if h["tag"] == "miskill")
sav = len(rows) - mis
print(f"dump>=5 fire>=80 无上限: n={len(rows)} miskill={mis} saved={sav}")
print(
    f"{'lab':6} {'sym':10} {'d':>3} {'f':>4} {'pnl':>8} {'tag':16} base"
)
for h in rows:
    mark = "  <<>120" if int(h.get("fire_hold_m") or 0) > 120 else ""
    print(
        f"{h['lab']:6} {h['sym']:10} {h.get('dump_hold_m'):3} "
        f"{h.get('fire_hold_m'):4} {h['base_pnl']:+8.1f} "
        f"{h['tag']:16} {h['base_reason']}{mark}"
    )
