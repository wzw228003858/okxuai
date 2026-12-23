# -*- coding: utf-8 -*-
"""Print h60 saved vs miskill shape from existing diag + current block tags."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DIAG = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"

d = json.loads(DIAG.read_text(encoding="utf-8"))
block = json.loads(BLOCK.read_text(encoding="utf-8"))["by_exit"]["h60"]
tag_now = {(r["lab"], r["sym"]): r for r in block["rows"]}

print("=== current fullbase block ===")
print(
    f"n={block['n']} mis={block['n_miskill']} "
    f"rate={block['n_miskill']/max(1,block['n']):.1%} "
    f"sumΔ={block['sum_delta']}"
)
for r in block["rows"]:
    print(
        f"  {r['tag']:7} {r['lab']:6} {r['sym']:8} "
        f"Δ={r['delta']:+7.1f} noblock={r['noblock_reason']}"
    )

print("\n=== diag rows retagged to current block ===")
keys = [
    "hold_m", "peak", "mae", "rc", "depth", "downs", "net_last",
    "bounce", "grind", "mae_gap", "hi_gap", "net_first15", "max_up",
]
for r in d["rows"]:
    meta = tag_now.get((r["lab"], r["sym"]))
    tag = meta["tag"] if meta else "?"
    old = r["tag"]
    mark = "" if tag == old else f" (was {old})"
    print(
        f"{tag:7}{mark:12} {r['lab']:6} {r['sym']:8} "
        f"hold={r.get('hold_m')} peak={r.get('peak')} mae={r.get('mae')} "
        f"rc={r.get('rc')} depth={r.get('depth')} bounce={r.get('bounce')} "
        f"grind={r.get('grind')} downs={r.get('downs')} netL={r.get('net_last')} "
        f"mae_gap={r.get('mae_gap')} hi_gap={r.get('hi_gap')} n15={r.get('net_first15')}"
    )

saved = []
mis = []
for r in d["rows"]:
    meta = tag_now.get((r["lab"], r["sym"]))
    if not meta:
        continue
    row = {**r, "tag": meta["tag"], "delta": meta["delta"]}
    if meta["tag"] == "saved":
        saved.append(row)
    elif meta["tag"] == "miskill":
        mis.append(row)

print(f"\nretagged saved={len(saved)} mis={len(mis)}")


def summ(xs, key):
    vs = sorted(float(x[key]) for x in xs if x.get(key) is not None)
    if not vs:
        return None
    return {
        "min": round(vs[0], 5),
        "p50": round(vs[len(vs) // 2], 5),
        "max": round(vs[-1], 5),
        "mean": round(sum(vs) / len(vs), 5),
    }


print("\n--- feature split (current tags) ---")
for k in keys:
    s, m = summ(saved, k), summ(mis, k)
    print(f"{k:12} saved {s} | mis {m}")

# probes that kill all current mis
print("\n--- probes kill-all-mis (current) ---")


def score(pred):
    ks = sum(1 for r in saved if pred(r))
    km = sum(1 for r in mis if pred(r))
    keep = [r for r in saved + mis if pred(r)]
    return ks, km, round(sum(r["delta"] for r in keep), 2), len(keep)


cands = [
    ("mae>=0.05", lambda r: float(r["mae"]) >= 0.05),
    ("mae>=0.055", lambda r: float(r["mae"]) >= 0.055),
    ("rc<=-0.05", lambda r: float(r["rc"]) <= -0.05),
    ("depth>=0.95", lambda r: float(r["depth"]) >= 0.95),
    ("bounce<=0.03", lambda r: float(r["bounce"]) <= 0.03),
    ("bounce<=0.028", lambda r: float(r["bounce"]) <= 0.028),
    ("hold_m>=40", lambda r: float(r["hold_m"]) >= 40),
    ("hold_m>=42", lambda r: float(r["hold_m"]) >= 42),
    ("peak>=0.002", lambda r: float(r["peak"]) >= 0.002),
    ("peak>=0.003", lambda r: float(r["peak"]) >= 0.003),
    ("hi_gap<=-0.015", lambda r: float(r["hi_gap"]) <= -0.015),
    ("hi_gap<=-0.02", lambda r: float(r["hi_gap"]) <= -0.02),
    ("mae_gap<=0.004", lambda r: float(r["mae_gap"]) <= 0.004),
    ("net_last>=0.022", lambda r: float(r["net_last"]) >= 0.022),
    ("grind>=5", lambda r: int(r["grind"]) >= 5),
    ("downs>=18", lambda r: int(r["downs"]) >= 18),
    ("mae>=0.05 & hold>=40", lambda r: float(r["mae"]) >= 0.05 and float(r["hold_m"]) >= 40),
    ("peak>=0.003 & hold>=40", lambda r: float(r["peak"]) >= 0.003 and float(r["hold_m"]) >= 40),
    ("hi_gap<=-0.015 & hold>=40", lambda r: float(r["hi_gap"]) <= -0.015 and float(r["hold_m"]) >= 40),
    ("peak>=0.002 & mae>=0.05", lambda r: float(r["peak"]) >= 0.002 and float(r["mae"]) >= 0.05),
    ("bounce<=0.03 & hold>=40", lambda r: float(r["bounce"]) <= 0.03 and float(r["hold_m"]) >= 40),
    ("hi_gap<=-0.02 & peak>=0.002", lambda r: float(r["hi_gap"]) <= -0.02 and float(r["peak"]) >= 0.002),
]

for name, pred in cands:
    ks, km, dsum, n = score(pred)
    flag = "ZERO_MIS" if km == 0 else ""
    print(f"  {name:35} keepS={ks}/{len(saved)} keepM={km}/{len(mis)} n={n} Δ={dsum:+.1f} {flag}")
