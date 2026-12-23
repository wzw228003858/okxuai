# -*- coding: utf-8 -*-
import json
from pathlib import Path

p = json.loads(
    Path("runs/bt_flows/F_probe_bj01_aixbt_block_vs_base_11.json").read_text(
        encoding="utf-8"
    )
)
rows = [r for r in p["rows"] if not r["after_120"]]
late = [r for r in p["rows"] if r["after_120"]]
sb = sum(r["base_pnl"] for r in rows)
sk = sum(r["block_pnl"] for r in rows)
print(
    f"加 fire≤120：只留这 {len(rows)} 笔（误杀 {sum(1 for r in rows if r['tag']=='miskill')}）"
)
print(f"不拦={sb:+.1f}  拦={sk:+.1f}  Δ={sk-sb:+.1f}")
print(f"{'lab':6} {'sym':10} {'f':>4} {'不拦':>8} {'拦':>8} {'Δ':>7} tag base")
for r in rows:
    print(
        f"{r['lab']:6} {r['sym']:10} {r['fire_hold_m']:4} "
        f"{r['base_pnl']:+8.1f} {r['block_pnl']:+8.1f} {r['delta']:+7.1f} "
        f"{r['tag']:16} {r['base_reason']}"
    )
print("--- 被上限踢掉、不再拦的 6 笔（对照）---")
for r in late:
    print(
        f"{r['lab']:6} {r['sym']:10} {r['fire_hold_m']:4} "
        f"不拦={r['base_pnl']:+.1f} 若仍拦={r['block_pnl']:+.1f} Δ={r['delta']:+.1f} "
        f"{r['tag']} {r['base_reason']}"
    )
