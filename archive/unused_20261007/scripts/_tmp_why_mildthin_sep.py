# -*- coding: utf-8 -*-
"""Why mild_thin_skip beat head1/bare on sep26 — blotter dig."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"


def load(tag: str) -> list[dict]:
    return json.loads((FLOW / f"F_trades_{tag}_sep26.json").read_text(encoding="utf-8"))


def key(t: dict) -> tuple:
    return (str(t.get("entry_bj") or ""), str(t.get("inst") or ""), str(t.get("side") or ""))


def bag(trades: list[dict]) -> dict:
    by_rs = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_day = defaultdict(float)
    for t in trades:
        k = f"{t.get('reason')}|{t.get('side')}"
        by_rs[k]["n"] += 1
        by_rs[k]["pnl"] += float(t.get("pnl") or 0)
        by_day[str(t.get("day") or "")] += float(t.get("pnl") or 0)
    return {
        "n": len(trades),
        "sum": round(sum(float(t.get("pnl") or 0) for t in trades), 1),
        "reasons": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_rs.items(), key=lambda x: x[1]["pnl"])
        },
        "worst_days": [
            {"day": d, "pnl": round(p, 1)}
            for d, p in sorted(by_day.items(), key=lambda x: x[1])[:8]
        ],
        "best_days": [
            {"day": d, "pnl": round(p, 1)}
            for d, p in sorted(by_day.items(), key=lambda x: -x[1])[:5]
        ],
    }


bare = load("A_bj01_alt_bare")
mild = load("A_bj01_alt_mildthin")
head = load("A_bj01_alt_head1")
single = load("A_bj01_alt_single")

sb = {key(t): t for t in bare}
sm = {key(t): t for t in mild}
sh = {key(t): t for t in head}

only_bare = [sb[k] for k in sb.keys() - sm.keys()]
only_mild = [sm[k] for k in sm.keys() - sb.keys()]
shared = [sm[k] for k in sb.keys() & sm.keys()]

print("=== bags ===")
for name, tr in ("bare", bare), ("mild", mild), ("head1", head), ("single", single):
    print(name, bag(tr)["n"], bag(tr)["sum"])
    print(" reasons", bag(tr)["reasons"])
    print(" worst", bag(tr)["worst_days"][:5])

print("\n=== bare-only (kicked/replaced by mild) ===")
print(
    "n",
    len(only_bare),
    "pnl",
    round(sum(float(t.get("pnl") or 0) for t in only_bare), 1),
)
for t in sorted(only_bare, key=lambda x: float(x.get("pnl") or 0))[:12]:
    print(
        t.get("entry_bj"),
        t.get("inst"),
        t.get("side"),
        t.get("reason"),
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px",
        round(float(t.get("px_ret") or 0), 4),
        "hold",
        t.get("hold_h"),
    )

print("\n=== mild-only (replacements) ===")
print(
    "n",
    len(only_mild),
    "pnl",
    round(sum(float(t.get("pnl") or 0) for t in only_mild), 1),
)
for t in sorted(only_mild, key=lambda x: -float(x.get("pnl") or 0))[:12]:
    print(
        t.get("entry_bj"),
        t.get("inst"),
        t.get("side"),
        t.get("reason"),
        "pnl",
        round(float(t.get("pnl") or 0), 1),
        "px",
        round(float(t.get("px_ret") or 0), 4),
        "hold",
        t.get("hold_h"),
    )

print("\n=== shared pnl delta (same key, mild-bare) — should be ~0 if same path ===")
# shared keys may have different pnl due to sizing/path
dsum = 0.0
for k in sb.keys() & sm.keys():
    dsum += float(sm[k].get("pnl") or 0) - float(sb[k].get("pnl") or 0)
print("shared n", len(sb.keys() & sm.keys()), "mild-bare pnl delta", round(dsum, 1))

print("\n=== vs head1: what mild kept that head skipped ===")
# head skips rank0+1; mild may keep thick extremes
only_mild_vs_h = [sm[k] for k in sm.keys() - sh.keys()]
only_h_vs_m = [sh[k] for k in sh.keys() - sm.keys()]
print(
    "mild not in head1 n",
    len(only_mild_vs_h),
    "pnl",
    round(sum(float(t.get("pnl") or 0) for t in only_mild_vs_h), 1),
)
print(
    "head1 not in mild n",
    len(only_h_vs_m),
    "pnl",
    round(sum(float(t.get("pnl") or 0) for t in only_h_vs_m), 1),
)
# trail among mild-not-head
tr = [t for t in only_mild_vs_h if t.get("reason") == "trail"]
sl = [t for t in only_mild_vs_h if t.get("reason") == "sl"]
print(
    "mild∉head trail",
    len(tr),
    round(sum(float(t.get("pnl") or 0) for t in tr), 1),
    "sl",
    len(sl),
    round(sum(float(t.get("pnl") or 0) for t in sl), 1),
)

# Sep1 first wave: bare had BICO+CRCL+DASH; mild dropped BICO
print("\n=== Sep1 00:00 entries ===")
for name, trs in ("bare", bare), ("mild", mild), ("single", single), ("head1", head):
    rows = [t for t in trs if str(t.get("entry_bj") or "").startswith("2026-09-01 00:")]
    print(
        name,
        [
            (
                t.get("inst"),
                t.get("side"),
                t.get("reason"),
                round(float(t.get("pnl") or 0), 1),
            )
            for t in rows
        ],
    )
