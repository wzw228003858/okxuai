#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Find USELESS-like historical losers for deny list."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"


def main() -> None:
    p = FLOW / "screen_profitable_coins_1y_compound.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    u = next(x for x in d["all_traded"] if x["base"] == "USELESS")
    print("USELESS", u)
    print("window", d.get("window"))
    print("rules", d.get("rules"))

    # Similar: enough samples, negative avg ret, not winners
    # USELESS: n=25, win=48, sl=32, avg=-1.625
    cands = []
    for x in d["all_traded"]:
        n = int(x["n"])
        avg = float(x.get("avg_ret_pct") or 0)
        pnl = float(x.get("pnl") or 0)
        sl = float(x.get("sl_pct") or 0)
        win = float(x.get("win_pct") or 0)
        if n < 5:
            continue
        if avg >= 0 or pnl >= 0:
            continue
        cands.append(x)

    # tiers
    # A: avg_ret <= USELESS avg (-1.625) and n>=5
    # B: avg_ret < -1.0 and n>=8 (chronic mild losers)
    # C: sl_pct >= 30 and avg < 0 and n>=8
    useless_avg = float(u["avg_ret_pct"])
    tier_a = [x for x in cands if float(x["avg_ret_pct"]) <= useless_avg]
    tier_b = [
        x
        for x in cands
        if float(x["avg_ret_pct"]) < -1.0 and int(x["n"]) >= 8
    ]
    tier_c = [
        x
        for x in cands
        if float(x["sl_pct"]) >= 30 and int(x["n"]) >= 8 and float(x["avg_ret_pct"]) < 0
    ]

    def show(title: str, xs: list) -> None:
        xs = sorted(xs, key=lambda z: float(z["avg_ret_pct"]))
        print(f"\n=== {title} n={len(xs)} ===")
        for x in xs:
            print(
                f"  {x['base']:12} n={x['n']:3} win={x['win_pct']:5.1f}% "
                f"sl={x['sl_pct']:5.1f}% avg={x['avg_ret_pct']:7.3f}% "
                f"pnl={x['pnl']:.0f} live={x.get('in_live_uni')}"
            )

    show("tierA avg<=USELESS", tier_a)
    show("tierB avg<-1% n>=8", tier_b)
    show("tierC sl>=30% n>=8 avg<0", tier_c)

    # union recommended deny
    by = {}
    for x in tier_a + tier_b + tier_c:
        by[x["inst"]] = x
    union = sorted(by.values(), key=lambda z: float(z["avg_ret_pct"]))
    show("UNION deny candidates", union)

    # also load h1 deny overlap
    h1 = FLOW / "live_deny_h1_losers_oos_last1y.json"
    if h1.exists():
        hd = json.loads(h1.read_text(encoding="utf-8"))
        h1_set = set(hd.get("new_deny") or [])
        overlap = [x for x in union if x["inst"] in h1_set]
        only_screen = [x for x in union if x["inst"] not in h1_set]
        print(f"\noverlap with h1_oos_deny: {len(overlap)}")
        for x in overlap:
            print(" ", x["base"])
        print(f"screen-only: {len(only_screen)}")
        for x in only_screen:
            print(" ", x["base"])

    out = {
        "name": "useless_like_deny_last1y",
        "ref": "USELESS",
        "ref_stats": u,
        "window": d.get("window"),
        "rules_note": d.get("rules"),
        "criteria": {
            "n_min": 5,
            "tier_a": "avg_ret_pct <= USELESS (-1.625) and pnl<0 n>=5",
            "tier_b": "avg_ret_pct < -1.0 and n>=8 and pnl<0",
            "tier_c": "sl_pct >= 30 and n>=8 and avg_ret_pct<0 and pnl<0",
            "union": "tier_a | tier_b | tier_c",
        },
        "instruments": [x["inst"] for x in union],
        "bases": [x["base"] for x in union],
        "stats": union,
    }
    out_path = FLOW / "deny_useless_like_last1y.json"
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("\nWrote", out_path, "n=", len(union))


if __name__ == "__main__":
    main()
