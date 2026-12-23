# -*- coding: utf-8 -*-
import json
from pathlib import Path

d = json.loads(
    Path("runs/bt_flows/F_probe_bj01_plat_exit_variants.json").read_text(encoding="utf-8")
)
v2 = {(h["lab"], h["inst"]) for h in d["variants"]["v2_m4r3"]["hits"]}
for name in ["plat4_m4r3", "plat35_m4r3", "plat300_m4r3", "m35r3", "m3r3", "peak90_m4r3"]:
    s = d["variants"][name]
    print(f"\n=== {name} sum={s['sum_delta']} n={s['n_fire']} mis={s['n_miskill']} ===")
    for h in s["hits"]:
        mark = "NEW" if (h["lab"], h["inst"]) not in v2 else "   "
        print(
            f"  {mark} {h['lab']} {h['inst']:8} {h['tag']:7} "
            f"d={h['delta']:+7.1f} base={h['base_pnl']:+.1f}/{h['base_reason']} "
            f"hold={h['hold']} mae={h['mae_pct']}% rc={h['rc_pct']}%"
        )
