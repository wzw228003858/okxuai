# -*- coding: utf-8 -*-
"""Why ledger sum fell after h60 mae5.5%+bounce5% full-window reanchor."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
MONTHS = (
    "jan25 feb25 mar25 apr25 may25 jun25 jul25 aug25 sep25 "
    "oct25 nov25 dec25 jan26 feb26 mar26 apr26 may26 jun26 jul26 aug26 sep26"
).split()

# Pre-tighten aave seed (from probe REF / prior ledger)
OLD = {
    "jan25": 756.9,
    "feb25": 662.7,
    "mar25": 339.9,
    "apr25": 847.1,
    "may25": 519.3,
    "jun25": 706.0,
    "jul25": 1592.8,
    "aug25": 280.2,
    "sep25": 420.8,
    "oct25": 979.2,
    "nov25": 467.9,
    "dec25": 551.8,
    "jan26": 1512.0,
    "feb26": 465.8,
    "mar26": 593.0,
    "apr26": 1240.1,
    "may26": 1359.7,
    "jun26": 1520.4,
    "jul26": 812.1,
    "aug26": 442.2,
    "sep26": 709.5,
}

SPECIAL = {
    "ct_shape",
    "vh_exit",
    "park4_exit",
    "fade3_exit",
    "act10_exit",
    "wif_exit",
    "aave_exit",
    "shallow_mae",
}


def last_eq(lab: str) -> float:
    p = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return float(last["已实现权益"])


def main() -> None:
    rows = []
    for lab in MONTHS:
        new = last_eq(lab)
        old = float(OLD[lab])
        rows.append((lab, old, new, new - old))

    print("=== month d (new-old) ===", flush=True)
    for lab, old, new, d in rows:
        if abs(d) >= 0.05:
            print(f"{lab:6} {old:8.1f} -> {new:8.1f}  d={d:+8.1f}", flush=True)
    print(
        f"SUM old={sum(OLD[m] for m in MONTHS):.1f} new={sum(r[2] for r in rows):.1f} "
        f"d={sum(r[3] for r in rows):+.1f}",
        flush=True,
    )

    neg = sorted([r for r in rows if r[3] < -0.5], key=lambda x: x[3])
    pos = sorted([r for r in rows if r[3] > 0.5], key=lambda x: -x[3])
    print("\n=== top losers ===", flush=True)
    for lab, old, new, d in neg[:8]:
        print(f"  {lab} {d:+.1f}", flush=True)
    print("=== top gainers ===", flush=True)
    for lab, old, new, d in pos[:8]:
        print(f"  {lab} {d:+.1f}", flush=True)

    block = json.loads(
        (FLOW / "F_probe_bj01_special_exits_block_vs_base.json").read_text(encoding="utf-8")
    )["by_exit"]
    print("\n=== special-exit knife d (block-noblock) on NEW fires ===", flush=True)
    for lab, s in block.items():
        print(
            f"  {lab:6} n={s['n']:2} knife_d={s['sum_delta']:+8.1f} "
            f"mis={s['n_miskill']} saved={s['n_saved']}",
            flush=True,
        )

    h60 = block["h60"]
    print("\n=== h60 per-fire (new) ===", flush=True)
    by_lab_h60 = defaultdict(list)
    for r in h60["rows"]:
        by_lab_h60[r["lab"]].append(r)
        print(
            f"  {r['lab']:6} {r['sym']:8} {r['tag']:7} "
            f"block={r['block_pnl']:+7.1f} noblock={r['noblock_pnl']:+7.1f} "
            f"knife_d={r['delta']:+7.1f}",
            flush=True,
        )

    print("\n=== months with |eq_d|>=5: reason pnl buckets ===", flush=True)
    for lab, old, new, d in rows:
        if abs(d) < 5:
            continue
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        trades = json.loads(p.read_text(encoding="utf-8"))
        buckets: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            buckets[str(t.get("reason") or "?")].append(float(t["pnl"]))
        print(f"\n{lab} eq_d={d:+.1f} n={len(trades)}", flush=True)
        for reason, pnls in sorted(buckets.items(), key=lambda x: sum(x[1])):
            if reason in SPECIAL or abs(sum(pnls)) >= 20:
                print(
                    f"  {reason:16} n={len(pnls):3} sum={sum(pnls):+8.1f} "
                    f"mean={sum(pnls)/len(pnls):+.1f}",
                    flush=True,
                )
        if lab in by_lab_h60:
            for r in by_lab_h60[lab]:
                print(
                    f"  >> h60 {r['sym']} {r['tag']} knife_d={r['delta']:+.1f} "
                    f"(block={r['block_pnl']:+.1f} vs noblock={r['noblock_pnl']:+.1f})",
                    flush=True,
                )


if __name__ == "__main__":
    main()
