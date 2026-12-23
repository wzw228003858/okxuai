# -*- coding: utf-8 -*-
"""Diagnose bj01_aave jan25: day PnL + trade buckets (losers / big red days)."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
TRADES = FLOW / "F_trades_A_bj01_sm_slv06_aave_jan25.json"
DAILY = FLOW / "F_overnight_A_bj01_sm_slv06_aave_jan25_daily.csv"
OUT = FLOW / "F_diag_bj01_aave_jan25_loss.json"


def main() -> None:
    days = list(csv.DictReader(DAILY.open(encoding="utf-8-sig")))
    for d in days:
        d["pnl"] = float(d["当日盈亏"])
        d["eq"] = float(d["已实现权益"])
        d["dd"] = float(d["累计最大回撤%"])
    red = sorted(days, key=lambda x: x["pnl"])[:8]
    peak_eq = max(float(d["权益峰值"]) for d in days)
    end_eq = days[-1]["eq"]

    trades = json.loads(TRADES.read_text(encoding="utf-8"))
    by_reason: dict[str, list] = defaultdict(list)
    by_side_reason: dict[str, list] = defaultdict(list)
    losers = []
    winners = []
    for t in trades:
        pnl = float(t.get("pnl") or 0)
        reason = str(t.get("reason") or "?")
        side = str(t.get("side") or "?")
        by_reason[reason].append(pnl)
        by_side_reason[f"{side}|{reason}"].append(pnl)
        row = {
            "inst": str(t.get("inst") or "").split("-")[0],
            "side": side,
            "reason": reason,
            "pnl": round(pnl, 2),
            "entry_bj": t.get("entry_bj"),
            "exit_bj": t.get("exit_bj"),
            "hold_m": t.get("hold_m") or t.get("hold_min"),
        }
        (winners if pnl > 0 else losers).append(row)

    def bucket(d: dict[str, list]) -> list[dict]:
        out = []
        for k, pnls in d.items():
            out.append(
                {
                    "key": k,
                    "n": len(pnls),
                    "sum": round(sum(pnls), 2),
                    "avg": round(sum(pnls) / len(pnls), 2),
                }
            )
        out.sort(key=lambda x: x["sum"])
        return out

    # map trades to exit calendar day (BJ date prefix)
    day_trade_pnl: dict[str, list] = defaultdict(list)
    for t in trades:
        xb = str(t.get("exit_bj") or "")[:10]
        day_trade_pnl[xb].append(t)

    big_red_detail = []
    for d in red:
        day = d["日期"]
        ts = day_trade_pnl.get(day, [])
        big_red_detail.append(
            {
                "day": day,
                "day_pnl": round(d["pnl"], 2),
                "eq_end": round(d["eq"], 1),
                "n_trades": len(ts),
                "trades": [
                    {
                        "inst": str(x.get("inst") or "").split("-")[0],
                        "side": x.get("side"),
                        "reason": x.get("reason"),
                        "pnl": round(float(x.get("pnl") or 0), 2),
                        "entry_bj": x.get("entry_bj"),
                        "exit_bj": x.get("exit_bj"),
                    }
                    for x in sorted(ts, key=lambda x: float(x.get("pnl") or 0))
                ],
            }
        )

    losers_sorted = sorted(losers, key=lambda x: x["pnl"])
    payload = {
        "note": "bj01_aave jan25 loss/giveback diag from keep_trades + daily",
        "month_end_eq": end_eq,
        "peak_eq": peak_eq,
        "seed": 500.0,
        "vs_seed": round(end_eq - 500.0, 1),
        "giveback_from_peak": round(end_eq - peak_eq, 1),
        "max_dd_pct": days[-1]["dd"],
        "n_trades": len(trades),
        "n_winners": len(winners),
        "n_losers": len(losers),
        "sum_win": round(sum(x["pnl"] for x in winners), 2),
        "sum_lose": round(sum(x["pnl"] for x in losers), 2),
        "by_reason": bucket(by_reason),
        "by_side_reason": bucket(by_side_reason),
        "top_losers": losers_sorted[:15],
        "worst_days": big_red_detail,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"end={end_eq:.1f} peak={peak_eq:.1f} vs_seed={end_eq-500:+.1f} giveback={end_eq-peak_eq:+.1f}")
    print(f"win {len(winners)} {payload['sum_win']:+.1f} | lose {len(losers)} {payload['sum_lose']:+.1f}")
    print("--- by side|reason (worst first) ---")
    for b in payload["by_side_reason"][:12]:
        print(f"  {b['key']:28} n={b['n']:3} sum={b['sum']:+8.1f}")
    print("--- worst days ---")
    for d in big_red_detail[:6]:
        print(f"  {d['day']} day_pnl={d['day_pnl']:+.1f} eq={d['eq_end']}")
        for t in d["trades"][:6]:
            print(
                f"    {t['inst']:8} {t['side']:5} {t['reason']:16} {t['pnl']:+7.1f} "
                f"{t['entry_bj']} -> {t['exit_bj']}"
            )
    print("--- top losers ---")
    for t in losers_sorted[:10]:
        print(
            f"  {t['inst']:8} {t['side']:5} {t['reason']:16} {t['pnl']:+7.1f} "
            f"{t['entry_bj']} -> {t['exit_bj']}"
        )
    print(f"-> {OUT.name}")


if __name__ == "__main__":
    main()
