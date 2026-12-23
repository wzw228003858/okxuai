# -*- coding: utf-8 -*-
"""Grid thr on F_diag_h60_shape_split — target: keep_miskill=0 and sum_delta>0."""
from __future__ import annotations

import json
from itertools import product
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
SRC = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
OUT = FLOW / "F_diag_h60_thr_grid.json"


def main() -> None:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    rows = [r for r in d["rows"] if r.get("ok")]
    saved = [r for r in rows if r["tag"] == "saved"]
    mis = [r for r in rows if r["tag"] == "miskill"]

    mae_thr = [0.03, 0.04, 0.045, 0.05, 0.055, 0.06]
    rc_thr = [-0.03, -0.04, -0.045, -0.05, -0.055]
    depth_thr = [0.0, 0.88, 0.90, 0.92, 0.95, 0.97]
    net_last_thr = [0.02, 0.022, 0.024, 0.025, 0.027, 0.03]
    downs_thr = [15, 16, 17, 18, 19]
    bounce_thr = [0.03, 0.035, 0.04, 0.05, 0.06, 1.0]
    hold_max = [40, 45, 50, 55, 60]
    mae_gap_max = [0.003, 0.005, 0.008, 0.01, 1.0]

    hits = []
    for mae, rc, dep, nl, dn, bo, hm, mg in product(
        mae_thr, rc_thr, depth_thr, net_last_thr, downs_thr, bounce_thr, hold_max, mae_gap_max
    ):
        def pred(r, mae=mae, rc=rc, dep=dep, nl=nl, dn=dn, bo=bo, hm=hm, mg=mg):
            return (
                float(r["mae"]) >= mae - 1e-15
                and float(r["rc"]) <= rc + 1e-15
                and float(r["depth"]) >= dep - 1e-15
                and float(r["net_last"]) >= nl - 1e-15
                and int(r["downs"]) >= dn
                and float(r["bounce"]) <= bo + 1e-15
                and float(r["hold_m"]) <= hm + 1e-15
                and float(r["mae_gap"]) <= mg + 1e-15
            )

        keep = [r for r in rows if pred(r)]
        km = sum(1 for r in keep if r["tag"] == "miskill")
        if km > 0:
            continue
        ks = sum(1 for r in keep if r["tag"] == "saved")
        dsum = sum(float(r["delta"]) for r in keep)
        if dsum <= 0 and ks == 0:
            continue
        hits.append(
            {
                "mae": mae,
                "rc": rc,
                "depth": dep,
                "net_last": nl,
                "downs": dn,
                "bounce": bo,
                "hold_max": hm,
                "mae_gap": mg,
                "keep_saved": ks,
                "keep_miskill": km,
                "n_keep": len(keep),
                "sum_delta": round(dsum, 2),
                "syms": [r["sym"] for r in keep],
            }
        )

    hits.sort(key=lambda x: (-x["keep_saved"], -x["sum_delta"]))
    # also: any with sum_delta>0
    pos = [h for h in hits if h["sum_delta"] > 0]
    pos.sort(key=lambda x: (-x["keep_saved"], -x["sum_delta"]))

    # report feature ranges
    def rng(xs, k):
        vs = sorted(float(r[k]) for r in xs)
        return {"min": vs[0], "max": vs[-1], "p50": vs[len(vs) // 2]}

    payload = {
        "n_saved": len(saved),
        "n_miskill": len(mis),
        "saved_range": {k: rng(saved, k) for k in ("mae", "rc", "depth", "net_last", "downs", "bounce", "hold_m", "mae_gap")},
        "miskill_range": {k: rng(mis, k) for k in ("mae", "rc", "depth", "net_last", "downs", "bounce", "hold_m", "mae_gap")},
        "n_zero_mis_rules": len(hits),
        "n_positive_delta": len(pos),
        "top_keep_saved": hits[:20],
        "top_positive": pos[:20],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"zero_mis rules={len(hits)} positive_delta={len(pos)}")
    print("saved ranges:", payload["saved_range"])
    print("miskill ranges:", payload["miskill_range"])
    print("--- top by keep_saved (zero mis) ---")
    for h in hits[:15]:
        print(
            f"S={h['keep_saved']} Δ={h['sum_delta']:+.1f} "
            f"mae>={h['mae']} rc<={h['rc']} dep>={h['depth']} nl>={h['net_last']} "
            f"dn>={h['downs']} bo<={h['bounce']} hold<={h['hold_max']} gap<={h['mae_gap']} "
            f"{h['syms']}"
        )
    print("--- top positive Δ ---")
    for h in pos[:15]:
        print(
            f"S={h['keep_saved']} Δ={h['sum_delta']:+.1f} "
            f"mae>={h['mae']} rc<={h['rc']} dep>={h['depth']} nl>={h['net_last']} "
            f"dn>={h['downs']} bo<={h['bounce']} hold<={h['hold_max']} gap<={h['mae_gap']} "
            f"{h['syms']}"
        )


if __name__ == "__main__":
    main()
