# -*- coding: utf-8 -*-
import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
d = json.loads((FLOW / "F_probe_bj01_special_exits_block_vs_base.json").read_text(encoding="utf-8"))
rows = d["by_exit"]["h60"]["rows"]
orig_win = set(
    "oct25 nov25 dec25 jan26 feb26 mar26 apr26 may26 jun26 jul26 aug26 sep26".split()
)
print("CF miskills (noblock>0 and noblock>block):")
for r in rows:
    if r["tag"] != "miskill":
        continue
    inw = "IN_orig_win" if r["lab"] in orig_win else "OUT_jan25-sep25"
    print(
        f"  {r['lab']:6} {r['sym']:8} block={r['block_pnl']:+.1f} "
        f"noblock={r['noblock_pnl']:+.1f}({r['noblock_reason']}) {inw}"
    )
ow = [r for r in rows if r["lab"] in orig_win]
mis = [r for r in ow if r["tag"] == "miskill"]
print(f"\norig window oct25-sep26: n={len(ow)} CF_miskill={len(mis)} {[r['sym'] for r in mis]}")
early = [r for r in rows if r["lab"] not in orig_win]
print(
    f"jan25-sep25 only: n={len(early)} CF_miskill="
    f"{sum(1 for r in early if r['tag']=='miskill')} "
    f"{[r['sym'] for r in early if r['tag']=='miskill']}"
)
print("\norig screen (brain): 11 fires on sm08L oct25-sep26; miskill=ZEN+RAVE only (later trail).")
