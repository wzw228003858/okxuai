# -*- coding: utf-8 -*-
import json
from pathlib import Path

hits = json.loads(
    Path("runs/bt_flows/F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(
        encoding="utf-8"
    )
)["all_hits"]
for name, dmin, fmin, fmax in [
    ("d5_f80_120", 5, 80, 120),
    ("d8_f80_120", 8, 80, 120),
]:
    print("==", name)
    sav = 0.0
    for h in hits:
        d = int(h.get("dump_hold_m") or 0)
        f = int(h.get("fire_hold_m") or 0)
        if dmin <= d <= 99 and fmin <= f <= fmax:
            print(
                f"  {h['lab']} {h['sym']:8} d={d} f={f} "
                f"pnl={h['base_pnl']:+.1f} {h['tag']} base={h['base_reason']}"
            )
            if h["tag"] != "miskill":
                sav += float(h["base_pnl"])
    print(f"  save_base_pnl_sum={sav:.1f}")
