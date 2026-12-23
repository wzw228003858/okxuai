#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""List toxic coins 2022→now vs current deny list."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "runs" / "bt_flows" / "screen_profitable_coins_2022now_compound.json"
DENY = ROOT / "runs" / "deny_useless_like.json"
OUT = ROOT / "runs" / "bt_flows" / "deny_candidates_2022now.json"


def main() -> int:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    den = json.loads(DENY.read_text(encoding="utf-8"))
    banned = set(den.get("bases") or [])
    rows = d["all_traded"]

    def base_of(r: dict) -> str:
        return str(r.get("base") or str(r.get("inst") or "").split("-")[0])

    strict = [
        r
        for r in rows
        if float(r.get("avg_ret_pct") or 0) < -1.0
        and int(r.get("n") or 0) >= 5
        and float(r.get("pnl") or 0) < 0
    ]
    strict.sort(key=lambda x: float(x["avg_ret_pct"]))
    new = [r for r in strict if base_of(r) not in banned]
    already = [r for r in strict if base_of(r) in banned]

    # Stronger sample: n>=8
    solid_new = [r for r in new if int(r["n"]) >= 8]
    # Near miss
    near = [
        r
        for r in rows
        if float(r.get("avg_ret_pct") or 0) < -0.5
        and int(r.get("n") or 0) >= 8
        and float(r.get("pnl") or 0) < 0
        and base_of(r) not in banned
        and float(r.get("avg_ret_pct") or 0) >= -1.0
    ]
    near.sort(key=lambda x: float(x["avg_ret_pct"]))

    report = {
        "window": d.get("window"),
        "rules_screen": d.get("rules"),
        "deny_rule": "avg_ret_pct < -1.0 and n>=5 and pnl<0",
        "current_deny_n": len(banned),
        "strict_hit_n": len(strict),
        "already_in_deny": [base_of(r) for r in already],
        "new_candidates": [
            {
                "base": base_of(r),
                "inst": r["inst"],
                "n": r["n"],
                "win_pct": r["win_pct"],
                "sl_pct": r["sl_pct"],
                "avg_ret_pct": r["avg_ret_pct"],
                "pnl": r["pnl"],
            }
            for r in new
        ],
        "new_candidates_n_ge_8": [
            {
                "base": base_of(r),
                "n": r["n"],
                "win_pct": r["win_pct"],
                "sl_pct": r["sl_pct"],
                "avg_ret_pct": r["avg_ret_pct"],
                "pnl": r["pnl"],
            }
            for r in solid_new
        ],
        "near_miss_avg_neg05_to_neg1_n8": [
            {
                "base": base_of(r),
                "n": r["n"],
                "avg_ret_pct": r["avg_ret_pct"],
                "pnl": r["pnl"],
                "sl_pct": r["sl_pct"],
            }
            for r in near
        ],
        "strict_all": [
            {
                "base": base_of(r),
                "n": r["n"],
                "win_pct": r["win_pct"],
                "sl_pct": r["sl_pct"],
                "avg_ret_pct": r["avg_ret_pct"],
                "pnl": r["pnl"],
                "in_deny": base_of(r) in banned,
            }
            for r in strict
        ],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"window={report['window']}")
    print(f"strict={len(strict)} already={len(already)} NEW={len(new)} NEW_n>=8={len(solid_new)}")
    print("NEW (avg<-1 n>=5 pnl<0):")
    for r in new:
        print(
            f"  {base_of(r):12s} n={r['n']:3d} win={r['win_pct']:5.1f}% "
            f"sl={r['sl_pct']:5.1f}% avg={r['avg_ret_pct']:7.3f}% pnl={r['pnl']:10.2f}"
        )
    if not new:
        print("  (none)")
    print("NEW with n>=8:")
    for r in solid_new:
        print(
            f"  {base_of(r):12s} n={r['n']:3d} avg={r['avg_ret_pct']:7.3f}% pnl={r['pnl']:10.2f}"
        )
    if not solid_new:
        print("  (none)")
    print("already in deny hit:", ", ".join(report["already_in_deny"]) or "(none)")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
