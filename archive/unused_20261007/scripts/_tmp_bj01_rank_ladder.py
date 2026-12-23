# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import _bt_diag_bj01_double_skip_features as d  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
wins = [ovn._win(lab) for lab in d.MONTHS]
ovn._init(
    min(ovn._ms(w[1]) for w in wins),
    max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS,
)
maps = ovn._WORKER["maps"]
rows = []
for lab in d.MONTHS:
    trades = json.loads((FLOW / f"F_trades_A_bj01_bare_feat_{lab}.json").read_text(encoding="utf-8"))
    rows.extend(d._enrich_trades(maps, trades, lab))

print("rank counts", dict(sorted(Counter(r["pool_rank"] for r in rows).items())))
for rk in range(0, 8):
    sub = [r for r in rows if r["pool_rank"] == rk]
    if not sub:
        continue
    wr = sum(1 for r in sub if r["win"]) / len(sub)
    print(
        f"rank{rk}: n={len(sub)} WR={wr:.3f} pnl={sum(r['pnl'] for r in sub):.1f} "
        f"sl={sum(1 for r in sub if r.get('reason')=='sl')} "
        f"trail={sum(1 for r in sub if r.get('reason')=='trail')}"
    )

waves: dict = defaultdict(list)
for r in rows:
    waves[(r["lab"], r["entry_bj"][:13])].append(r)
with_h = []
without = []
for ws in waves.values():
    pnl = sum(r["pnl"] for r in ws)
    if any(r["pool_rank"] <= 1 for r in ws):
        with_h.append(pnl)
    else:
        without.append(pnl)
print(
    "waves_with_head",
    len(with_h),
    "mean",
    round(sum(with_h) / len(with_h), 1) if with_h else 0,
    "sum",
    round(sum(with_h), 1),
)
print(
    "waves_no_head",
    len(without),
    "mean",
    round(sum(without) / len(without), 1) if without else 0,
    "sum",
    round(sum(without), 1),
)

r0 = [r for r in rows if r["pool_rank"] == 0]
med = sorted(x["vol"] for x in r0)[len(r0) // 2]
thin = [r for r in r0 if r["vol"] < med]
thick = [r for r in r0 if r["vol"] >= med]
for name, sub in ("thin_r0", thin), ("thick_r0", thick):
    wr = sum(1 for r in sub if r["win"]) / len(sub)
    print(name, "n", len(sub), "WR", round(wr, 3), "pnl", round(sum(r["pnl"] for r in sub), 1))

# Predict fast SL with entry features? compare fast SL vs quick trail
fast_sl = [r for r in rows if r.get("reason") == "sl" and float(r.get("hold_h") or 0) <= 2]
quick_tr = [r for r in rows if r.get("reason") == "trail" and float(r.get("hold_h") or 0) <= 2]
print("\nfast_sl<=2h vs quick_trail<=2h entry feats:")
for name, sub in ("fast_sl", fast_sl), ("quick_tr", quick_tr):
    if not sub:
        continue
    def avg(k):
        xs = [float(r[k]) for r in sub if r.get(k) is not None]
        return round(sum(xs) / len(xs), 4) if xs else None
    print(
        name,
        "n",
        len(sub),
        "ar",
        avg("ar"),
        "turn",
        avg("turn_abs"),
        "share5",
        avg("score_share5"),
        "vol_log",
        avg("vol_log"),
        "rank",
        avg("pool_rank"),
        "dom",
        avg("leader_dom"),
    )

# soft rule: skip if thin vol AND (rank<=1) AND ar < median_head_ar (mild thin head)
heads = [r for r in rows if r["pool_rank"] <= 1]
med_ar = sorted(r["ar"] for r in heads)[len(heads) // 2]
med_vol_h = sorted(r["vol"] for r in heads)[len(heads) // 2]
cand = [
    r
    for r in heads
    if r["vol"] < med_vol_h and r["ar"] < med_ar
]
tb = [r for r in cand if not r["win"]]
fs = [r for r in cand if r["win"]]
print(
    "\nmild+thin head skip: n",
    len(cand),
    "tb",
    len(tb),
    "fs",
    len(fs),
    "net",
    round(-sum(r["pnl"] for r in tb) - sum(r["pnl"] for r in fs), 1),
)

# opposite: KEEP extreme thick heads, skip only thin mild
# also: skip rank1 more than rank0? rank1 weaker WR
