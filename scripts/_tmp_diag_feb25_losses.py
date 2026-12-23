# -*- coding: utf-8 -*-
"""feb25 现网 pnut 栈：亏单分桶 + 大亏腿 + 亏日。"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path("runs/bt_flows")
TAG = "A_bj01_sm_slv06_pnut"
LAB = "feb25"


def main() -> None:
    rows = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))
    win = [t for t in rows if float(t.get("pnl") or 0) > 1e-9]
    lose = [t for t in rows if float(t.get("pnl") or 0) < -1e-9]
    print(
        f"n={len(rows)} win={len(win)} lose={len(lose)} "
        f"sumPnl={sum(float(t.get('pnl') or 0) for t in rows):+.1f} "
        f"winPnl={sum(float(t['pnl']) for t in win):+.1f} "
        f"losePnl={sum(float(t['pnl']) for t in lose):+.1f}"
    )
    # month end from daily
    daily_p = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    last = None
    with daily_p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    if last:
        print(
            f"月末 eq={float(last['已实现权益']):.1f} "
            f"dd={float(last.get('累计最大回撤%') or 0):.1f}% "
            f"（种子500；{'绿月' if float(last['已实现权益'])>=500 else '亏月'}）"
        )

    by_rs: dict[tuple[str, str], list[float]] = defaultdict(list)
    for t in lose:
        by_rs[(str(t.get("reason") or ""), str(t.get("side") or ""))].append(
            float(t["pnl"])
        )
    print("\n亏单分桶 reason|side:")
    for (reason, side), pnls in sorted(by_rs.items(), key=lambda kv: sum(kv[1])):
        print(
            f"  {reason:22} {side:5} n={len(pnls):3} sum={sum(pnls):+8.1f} "
            f"avg={sum(pnls)/len(pnls):+.1f}"
        )

    print("\n大亏腿 top15:")
    for t in sorted(lose, key=lambda x: float(x["pnl"]))[:15]:
        print(
            f"  {str(t.get('entry_bj'))[:16]} {str(t.get('inst')).split('-')[0]:8} "
            f"{t.get('side'):5} {t.get('reason'):18} "
            f"pnl={float(t['pnl']):+7.1f} hold={float(t.get('hold_h') or 0):.1f}h "
            f"exit={str(t.get('exit_bj'))[:16]}"
        )

    print("\n日线亏日:")
    with daily_p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            pnl = float(row["当日盈亏"])
            if pnl < 0:
                print(
                    f"  {row['日期']} pnl={pnl:+.1f} eq={float(row['已实现权益']):.1f} "
                    f"ent={row['当日开仓']} trail={row['当日移动止损']} sl={row['当日止损']}"
                )


if __name__ == "__main__":
    main()
