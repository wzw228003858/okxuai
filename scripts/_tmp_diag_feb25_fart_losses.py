# -*- coding: utf-8 -*-
"""feb25 现网 fart 栈：亏单分桶 + 大亏腿 + 日线。"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path("runs/bt_flows")
TAG = "A_bj01_sm_slv06_fart"
LAB = "feb25"
OUT = FLOW / "F_diag_bj01_fart_feb25_losses.json"


def main() -> None:
    rows = json.loads((FLOW / f"F_trades_{TAG}_{LAB}.json").read_text(encoding="utf-8"))
    win = [t for t in rows if float(t.get("pnl") or 0) > 1e-9]
    lose = [t for t in rows if float(t.get("pnl") or 0) < -1e-9]
    sum_all = sum(float(t.get("pnl") or 0) for t in rows)
    sum_w = sum(float(t["pnl"]) for t in win)
    sum_l = sum(float(t["pnl"]) for t in lose)

    daily_p = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
    daily = []
    with daily_p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            daily.append(row)
    last = daily[-1] if daily else {}
    eq_end = float(last.get("已实现权益") or 0)
    dd = float(last.get("累计最大回撤%") or 0)

    by_all: dict[str, dict] = {}
    for t in rows:
        k = f"{t.get('reason')}|{t.get('side')}"
        b = by_all.setdefault(k, {"n": 0, "sum": 0.0})
        b["n"] += 1
        b["sum"] += float(t.get("pnl") or 0)

    by_lose: list[dict] = []
    by_rs: dict[tuple[str, str], list[float]] = defaultdict(list)
    for t in lose:
        by_rs[(str(t.get("reason") or ""), str(t.get("side") or ""))].append(
            float(t["pnl"])
        )
    for (reason, side), pnls in sorted(by_rs.items(), key=lambda kv: sum(kv[1])):
        by_lose.append(
            {
                "reason": reason,
                "side": side,
                "n": len(pnls),
                "sum": round(sum(pnls), 2),
                "avg": round(sum(pnls) / len(pnls), 2),
            }
        )

    killers = []
    for t in sorted(lose, key=lambda x: float(x["pnl"]))[:20]:
        killers.append(
            {
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": round(float(t["pnl"]), 2),
                "hold_h": round(float(t.get("hold_h") or 0), 2),
                "px_ret": t.get("px_ret"),
            }
        )

    loss_days = []
    for row in daily:
        pnl = float(row["当日盈亏"])
        if pnl >= 0:
            continue
        loss_days.append(
            {
                "date": row["日期"],
                "pnl": round(pnl, 2),
                "eq": round(float(row["已实现权益"]), 2),
                "ent": int(row["当日开仓"] or 0),
                "trail": int(row["当日移动止损"] or 0),
                "sl": int(row["当日止损"] or 0),
            }
        )

    # win buckets for contrast
    by_win: list[dict] = []
    by_wrs: dict[tuple[str, str], list[float]] = defaultdict(list)
    for t in win:
        by_wrs[(str(t.get("reason") or ""), str(t.get("side") or ""))].append(
            float(t["pnl"])
        )
    for (reason, side), pnls in sorted(
        by_wrs.items(), key=lambda kv: sum(kv[1]), reverse=True
    ):
        by_win.append(
            {
                "reason": reason,
                "side": side,
                "n": len(pnls),
                "sum": round(sum(pnls), 2),
                "avg": round(sum(pnls) / len(pnls), 2),
            }
        )

    # group killers by calendar day of exit
    by_exit_day: dict[str, list[dict]] = defaultdict(list)
    for t in lose:
        d = str(t.get("exit_bj") or "")[:10]
        by_exit_day[d].append(
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": t.get("side"),
                "reason": t.get("reason"),
                "pnl": round(float(t["pnl"]), 2),
                "entry_bj": t.get("entry_bj"),
            }
        )
    worst_exit_days = []
    for d, legs in by_exit_day.items():
        s = sum(x["pnl"] for x in legs)
        worst_exit_days.append(
            {"date": d, "n": len(legs), "sum": round(s, 2), "legs": legs}
        )
    worst_exit_days.sort(key=lambda x: x["sum"])

    out = {
        "note": "现网 fart 基线 feb25 亏损诊断（月终仍绿；看亏单/回撤驱动）",
        "tag": TAG,
        "lab": LAB,
        "n": len(rows),
        "n_win": len(win),
        "n_lose": len(lose),
        "sum_pnl": round(sum_all, 2),
        "win_pnl": round(sum_w, 2),
        "lose_pnl": round(sum_l, 2),
        "eq_end": eq_end,
        "dd_pct": dd,
        "abs_loss_month": eq_end < 500,
        "by_reason_all": {
            k: {"n": v["n"], "sum": round(v["sum"], 2)}
            for k, v in sorted(by_all.items(), key=lambda kv: kv[1]["sum"])
        },
        "lose_buckets": by_lose,
        "win_buckets": by_win,
        "killers_top20": killers,
        "loss_days": loss_days,
        "worst_exit_days": worst_exit_days[:8],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"n={len(rows)} win={len(win)} lose={len(lose)} "
        f"sumPnl={sum_all:+.1f} winP={sum_w:+.1f} loseP={sum_l:+.1f}"
    )
    print(f"月末 eq={eq_end:.1f} dd={dd:.1f}% abs_loss={eq_end < 500}")
    print("\n亏单分桶:")
    for b in by_lose:
        print(
            f"  {b['reason']:22} {b['side']:5} n={b['n']:3} "
            f"sum={b['sum']:+8.1f} avg={b['avg']:+.1f}"
        )
    print("\n赢单分桶:")
    for b in by_win[:8]:
        print(
            f"  {b['reason']:22} {b['side']:5} n={b['n']:3} "
            f"sum={b['sum']:+8.1f} avg={b['avg']:+.1f}"
        )
    print("\n大亏腿 top15:")
    for t in killers[:15]:
        print(
            f"  {str(t['entry_bj'])[:16]} {t['inst']:10} {t['side']:5} "
            f"{str(t['reason']):18} pnl={t['pnl']:+8.1f} hold={t['hold_h']:.1f}h"
        )
    print("\n亏日:")
    for d in loss_days:
        print(
            f"  {d['date']} pnl={d['pnl']:+7.1f} eq={d['eq']:.1f} "
            f"ent={d['ent']} trail={d['trail']} sl={d['sl']}"
        )
    print("\n最差出场日:")
    for d in worst_exit_days[:5]:
        legs = ", ".join(
            f"{x['inst']}{x['side'][0]}{x['reason'][:6]}{x['pnl']:+.0f}" for x in d["legs"]
        )
        print(f"  {d['date']} n={d['n']} sum={d['sum']:+.1f} | {legs}")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
