# -*- coding: utf-8 -*-
"""Deeper dig: why head1 portfolio > bare while head trades net +. Path / exit / size."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
diag = json.loads((FLOW / "F_diag_bj01_double_skip_features.json").read_text(encoding="utf-8"))

# rebuild enriched from trades + reuse analyze helpers by re-importing
import os
import sys

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import _bt_diag_bj01_double_skip_features as diagmod  # noqa: E402

MONTHS = diagmod.MONTHS
wins = [ovn._win(lab) for lab in MONTHS]
keep = min(ovn._ms(w[1]) for w in wins)
last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
ovn._init(keep, last)
maps = ovn._WORKER["maps"]

rows = []
for lab in MONTHS:
    tp = FLOW / f"F_trades_A_bj01_bare_feat_{lab}.json"
    trades = json.loads(tp.read_text(encoding="utf-8"))
    rows.extend(diagmod._enrich_trades(maps, trades, lab))

heads = [r for r in rows if r["double_skip_target"]]
true_bad = [r for r in heads if not r["win"]]
false_skip = [r for r in heads if r["win"]]


def bucket_hold(rows, edges=(0.5, 1, 2, 6, 24)):
    bags = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for r in rows:
        h = float(r.get("hold_h") or 0)
        label = f">{edges[-1]}"
        for e in edges:
            if h <= e:
                label = f"<={e}h"
                break
        bags[label]["n"] += 1
        bags[label]["pnl"] += r["pnl"]
    return {k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in bags.items()}


def reason_hold(rows):
    bag = defaultdict(lambda: {"n": 0, "pnl": 0.0, "hold": []})
    for r in rows:
        k = str(r.get("reason") or "")
        bag[k]["n"] += 1
        bag[k]["pnl"] += r["pnl"]
        bag[k]["hold"].append(float(r.get("hold_h") or 0))
    out = {}
    for k, v in bag.items():
        hs = sorted(v["hold"])
        out[k] = {
            "n": v["n"],
            "pnl": round(v["pnl"], 1),
            "hold_p50": round(hs[len(hs) // 2], 2) if hs else None,
        }
    return dict(sorted(out.items(), key=lambda x: x[1]["pnl"]))


print("=== true_bad reasons ===")
print(json.dumps(reason_hold(true_bad), ensure_ascii=False, indent=2))
print("=== false_skip reasons ===")
print(json.dumps(reason_hold(false_skip), ensure_ascii=False, indent=2))
print("=== true_bad hold buckets ===")
print(bucket_hold(true_bad))
print("=== false_skip hold buckets ===")
print(bucket_hold(false_skip))

# early-month head SL vs late
print("=== head SL by day-of-month (bare) ===")
sl = [r for r in heads if r.get("reason") == "sl"]
by_dom = defaultdict(lambda: {"n": 0, "pnl": 0.0})
for r in sl:
    day = str(r.get("day") or "")
    dom = int(day[-2:]) if len(day) >= 10 else 0
    bucket = "d01-05" if dom <= 5 else ("d06-15" if dom <= 15 else "d16-31")
    by_dom[bucket]["n"] += 1
    by_dom[bucket]["pnl"] += r["pnl"]
print({k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in sorted(by_dom.items())})

# rank0 vs rank1 winrate
for rk in (0, 1):
    sub = [r for r in heads if r["pool_rank"] == rk]
    wr = sum(1 for r in sub if r["win"]) / len(sub) if sub else 0
    print(
        f"rank{rk}: n={len(sub)} WR={wr:.3f} pnl={sum(r['pnl'] for r in sub):.1f} "
        f"tb={sum(1 for r in sub if not r['win'])} fs={sum(1 for r in sub if r['win'])}"
    )

# mild-head losers: ar below false_skip median, still lose
med_ar_fs = sorted(r["ar"] for r in false_skip)[len(false_skip) // 2]
mild_bad = [r for r in true_bad if r["ar"] < med_ar_fs]
ext_bad = [r for r in true_bad if r["ar"] >= med_ar_fs]
mild_fs = [r for r in false_skip if r["ar"] < med_ar_fs]
ext_fs = [r for r in false_skip if r["ar"] >= med_ar_fs]
print(f"false_skip median ar={med_ar_fs:.4f}")
print(
    f"mild ar true_bad n={len(mild_bad)} pnl={sum(r['pnl'] for r in mild_bad):.1f} | "
    f"ext true_bad n={len(ext_bad)} pnl={sum(r['pnl'] for r in ext_bad):.1f}"
)
print(
    f"mild ar false_skip n={len(mild_fs)} pnl={sum(r['pnl'] for r in mild_fs):.1f} | "
    f"ext false_skip n={len(ext_fs)} pnl={sum(r['pnl'] for r in ext_fs):.1f}"
)

# thin vol losers
med_vol = sorted(r["vol"] for r in heads)[len(heads) // 2]
for name, pred in [
    ("thin_vol", lambda r: r["vol"] < med_vol),
    ("thick_vol", lambda r: r["vol"] >= med_vol),
    ("rank0_mild_ar", lambda r: r["pool_rank"] == 0 and r["ar"] < med_ar_fs),
    ("rank0_ext_ar", lambda r: r["pool_rank"] == 0 and r["ar"] >= med_ar_fs),
    ("rank1_mild_ar", lambda r: r["pool_rank"] == 1 and r["ar"] < med_ar_fs),
    ("fast_sl_<=1h", lambda r: r.get("reason") == "sl" and float(r.get("hold_h") or 0) <= 1),
    ("sl_any", lambda r: r.get("reason") == "sl"),
    ("carry_flat", lambda r: r.get("reason") == "bj_carry_1h_flat"),
    ("div_exit", lambda r: r.get("reason") == "div_exit"),
]:
    sub = [r for r in heads if pred(r)]
    if not sub:
        continue
    tb = [r for r in sub if not r["win"]]
    fs = [r for r in sub if r["win"]]
    # if we skip this subset only
    saved = -sum(r["pnl"] for r in tb)
    lost = sum(r["pnl"] for r in fs)
    print(
        f"SKIP {name}: n={len(sub)} tb={len(tb)} fs={len(fs)} "
        f"net_if_skip={saved - lost:.1f} (avoid {saved:.1f} miss {lost:.1f})"
    )

# path: first 3 head trades each month pnl
print("=== first-wave head impact by month ===")
for lab in MONTHS:
    h = [r for r in heads if r["lab"] == lab]
    h = sorted(h, key=lambda r: str(r["entry_bj"]))
    first = h[:6]
    rest = h[6:]
    print(
        lab,
        "first6_pnl",
        round(sum(r["pnl"] for r in first), 1),
        "rest_pnl",
        round(sum(r["pnl"] for r in rest), 1),
        "first6_sl",
        sum(1 for r in first if r.get("reason") == "sl"),
    )

out = {
    "paradox": "heads WR/pnl better than nonheads in bare; feature skip rules all net-negative at trade level",
    "implication": "double-skip portfolio edge is path/compounding/replacement, not head-trade edge",
    "true_bad_reasons": reason_hold(true_bad),
    "false_skip_reasons": reason_hold(false_skip),
}
(FLOW / "F_diag_bj01_double_skip_path.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
)
print("wrote path dig", flush=True)
