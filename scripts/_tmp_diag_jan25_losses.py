# -*- coding: utf-8 -*-
"""jan25 现网 pnut 栈：亏单分桶 + 大亏腿。"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path("runs/bt_flows")
TAG = "A_bj01_sm_slv06_pnut"
LAB = "jan25"


def main() -> None:
    rows = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))
    win = [t for t in rows if float(t.get("pnl") or 0) > 1e-9]
    lose = [t for t in rows if float(t.get("pnl") or 0) < -1e-9]
    flat = [t for t in rows if abs(float(t.get("pnl") or 0)) <= 1e-9]
    print(
        f"n={len(rows)} win={len(win)} lose={len(lose)} flat={len(flat)} "
        f"sumPnl={sum(float(t.get('pnl') or 0) for t in rows):+.1f} "
        f"winPnl={sum(float(t['pnl']) for t in win):+.1f} "
        f"losePnl={sum(float(t['pnl']) for t in lose):+.1f}"
    )

    by_rs: dict[tuple[str, str], list[float]] = defaultdict(list)
    for t in lose:
        side = str(t.get("side") or "")
        reason = str(t.get("reason") or "")
        by_rs[(reason, side)].append(float(t["pnl"]))

    print("\n亏单分桶 reason|side:")
    items = sorted(by_rs.items(), key=lambda kv: sum(kv[1]))
    for (reason, side), pnls in items:
        print(
            f"  {reason:22} {side:5} n={len(pnls):3} sum={sum(pnls):+8.1f} "
            f"avg={sum(pnls)/len(pnls):+.1f}"
        )

    print("\n大亏腿 top15:")
    lose_sorted = sorted(lose, key=lambda t: float(t["pnl"]))
    for t in lose_sorted[:15]:
        print(
            f"  {str(t.get('entry_bj'))[:16]} {str(t.get('inst')).split('-')[0]:8} "
            f"{t.get('side'):5} {t.get('reason'):18} "
            f"pnl={float(t['pnl']):+7.1f} hold={float(t.get('hold_h') or 0):.1f}h "
            f"exit={str(t.get('exit_bj'))[:16]}"
        )

    # daily from csv
    import csv

    daily = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    if daily.exists():
        print("\n日线亏日 (pnl<0):")
        with daily.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    pnl = float(row.get("日盈亏") or row.get("pnl") or 0)
                except Exception:
                    continue
                if pnl < -1e-6:
                    day = row.get("日期") or row.get("day")
                    eq = row.get("已实现权益") or row.get("eq")
                    print(f"  {day} pnl={pnl:+.1f} eq={eq}")

    # vs old aave month end
    print("\n月末: pnut 1122.8 vs 旧aave 1054.6（月仍绿，种子500）")


if __name__ == "__main__":
    main()
