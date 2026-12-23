# -*- coding: utf-8 -*-
"""Why aave BT fired 0 vs screen 12: inspect seed longs + probe trades + BT flag."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path("runs/bt_flows")
SEED = "F_trades_A_bj01_sm_slv06_wifseed_{lab}.json"
PROBE = "F_trades_A_bj01_sm_slv06_aave_{lab}.json"
TIGHT = FLOW / "F_probe_bj01_aave_exit_wifseed_screen_tight.json"

# expected fires from soft8 screen
tight = json.loads(TIGHT.read_text(encoding="utf-8"))
hits = tight["all_hits"]
print(f"screen soft8 fires={len(hits)} miskill={tight['n_miskill']}")

for h in hits:
    lab = h["lab"]
    inst = h["inst"]
    ebj = h["entry_bj"]
    seed_p = FLOW / SEED.format(lab=lab)
    probe_p = FLOW / PROBE.format(lab=lab)
    seed = next(
        (
            t
            for t in json.loads(seed_p.read_text(encoding="utf-8"))
            if t.get("inst") == inst
            and t.get("entry_bj") == ebj
            and str(t.get("side")) == "long"
        ),
        None,
    )
    probe = None
    if probe_p.exists():
        probe = next(
            (
                t
                for t in json.loads(probe_p.read_text(encoding="utf-8"))
                if t.get("inst") == inst
                and t.get("entry_bj") == ebj
                and str(t.get("side")) == "long"
            ),
            None,
        )
    print(
        f"\n{lab} {inst.split('-')[0]} entry={ebj}\n"
        f"  screen fire@{h['aave_fire_bj']} hold={h['hold_m_at_fire']} "
        f"rc={h['rc_pct']}% peak={h['peak_pct']}%\n"
        f"  seed  exit={seed.get('exit_bj') if seed else None} "
        f"reason={seed.get('reason') if seed else None} "
        f"pnl={seed.get('pnl') if seed else None}\n"
        f"  probe exit={probe.get('exit_bj') if probe else 'MISSING'} "
        f"reason={probe.get('reason') if probe else None} "
        f"pnl={probe.get('pnl') if probe else None}"
    )

# count reasons in probe jan25
p = FLOW / PROBE.format(lab="jan25")
rows = json.loads(p.read_text(encoding="utf-8"))
from collections import Counter

c = Counter(str(t.get("reason")) for t in rows if str(t.get("side")) == "long")
print("\njan25 probe long reasons:", dict(c))
print("any aave_exit in all probe months?", end=" ")
n = 0
for lab in [
    "jan25",
    "feb25",
    "may25",
    "jun25",
    "nov25",
    "may26",
    "jul26",
    "sep26",
]:
    pp = FLOW / PROBE.format(lab=lab)
    if not pp.exists():
        continue
    for t in json.loads(pp.read_text(encoding="utf-8")):
        if t.get("reason") == "aave_exit":
            n += 1
            print(lab, t.get("inst"), t.get("entry_bj"))
print("total aave_exit trades", n)

# confirm simulate signature has aave_exit
import sys

sys.path[:0] = ["scripts", "src"]
import inspect
import retest_live_6slot_anytime as a6

sig = inspect.signature(a6.simulate_6slot)
print("simulate has aave_exit param:", "aave_exit" in sig.parameters)
src = Path("scripts/retest_live_6slot_anytime.py").read_text(encoding="utf-8")
print("aave_exit_on refs:", src.count("aave_exit_on"))
print("aave_pending refs:", src.count("aave_pending"))
print('"aave_exit" string count:', src.count('"aave_exit"'))
