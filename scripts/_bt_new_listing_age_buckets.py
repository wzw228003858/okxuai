#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Age-since-list buckets for last-1y new USDT-SWAP legs (BJ00+01 Top3)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_screen_profitable_coins_1y as s  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

BJ = timezone(timedelta(hours=8))
UNI = ROOT / "runs" / "universe_all_usdt_swap.json"
OUT = ROOT / "runs" / "bt_flows" / "new_listing_age_buckets.json"
SL = 0.10
MARGIN = 50.0
LEVER = 5.0
FEE = 0.0005

# buckets: [lo_days, hi_days)
BUCKETS = [
    ("0-3d", 0, 3),
    ("3-7d", 3, 7),
    ("7-15d", 7, 15),
    ("15-30d", 15, 30),
    ("30d+", 30, 10_000),
]


def main() -> int:
    now = datetime.now(BJ)
    listed_after = int((now - timedelta(days=365)).timestamp() * 1000)
    items = json.loads(UNI.read_text(encoding="utf-8")).get("instruments") or []
    list_t = {
        str(it["instId"]): int(it.get("listTime") or 0)
        for it in items
        if str(it.get("instId") or "").endswith("-USDT-SWAP")
    }
    new_insts = {i for i, lt in list_t.items() if lt >= listed_after and lt > 0}

    panel = s.load_panel(s.all_universe())
    legs = s.build_legs(panel)
    print(f"legs={len(legs)} new_insts={len(new_insts)}", flush=True)

    buckets: dict[str, list] = {k: [] for k, _, _ in BUCKETS}
    other = []  # old coins
    for x in legs:
        inst = str(x["inst"])
        lt = list_t.get(inst) or 0
        if inst not in new_insts or lt <= 0:
            other.append(x)
            continue
        age_d = (int(x["ts"]) - lt) / 86400000.0
        if age_d < 0:
            continue
        placed = False
        for name, lo, hi in BUCKETS:
            if lo <= age_d < hi:
                buckets[name].append(x)
                placed = True
                break
        if not placed:
            buckets["30d+"].append(x)

    def stats(xs: list) -> dict:
        if not xs:
            return {"n": 0}
        notional = MARGIN * LEVER
        sum_ret = 0.0
        n_sl = 0
        n_win = 0
        pnl = 0.0
        for x in xs:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            sum_ret += ret
            n_sl += int(reason == "sl")
            leg_pnl = notional * ret - notional * FEE * 2
            pnl += leg_pnl
            if leg_pnl > 0:
                n_win += 1
        n = len(xs)
        return {
            "n": n,
            "avg_ret_pct": round(sum_ret / n * 100, 3),
            "win_pct": round(n_win / n * 100, 1),
            "sl_pct": round(n_sl / n * 100, 1),
            "pnl_fixed": round(pnl, 2),
        }

    report = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "rules": "BJ00+01 Top3→gate SL10%; only legs on coins listed within last 1y; fixed 50U*5x",
        "buckets": {name: stats(buckets[name]) for name, _, _ in BUCKETS},
        "old_coins_legs": stats(other),
    }
    # counterfactual: drop legs age<15 on new coins
    kept = []
    dropped = []
    for x in legs:
        inst = str(x["inst"])
        lt = list_t.get(inst) or 0
        if inst in new_insts and lt > 0:
            age_d = (int(x["ts"]) - lt) / 86400000.0
            if 0 <= age_d < 15:
                dropped.append(x)
                continue
        kept.append(x)
    report["filter_age15"] = {
        "dropped": stats(dropped),
        "kept_all_legs": stats(kept),
        "note": "drop new-coin legs with age<15d; kept includes old coins + new age>=15",
    }

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
