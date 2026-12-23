#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""No entry-window limit · max 12 slots · 1y board crush (TP3%/SL10%).

Live today: only open in first ~8min of each BJ hour.
This BT: every 1H bar can fill free slots if still on Top3→gate
(equivalent to removing the 8min gate for backtest resolution).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_12slot_no_window.json"
TXT = ROOT / "runs" / "bt_flows" / "live_12slot_no_window.txt"
REC = ROOT / "runs" / "recommend_F_12slot_no_window.json"


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    print(
        f"panel={len(panel)} deny={len(deny)} hours={len(stamps)} "
        f"TP{int(a6.TP*100)}% SL{int(a6.SL*100)}% hold≤{a6.MAX_HOLD_H}h lever={bt.LEVER}",
        flush=True,
    )

    windows = [("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365)]
    variants = {
        "slots6_no_window": 6,
        "slots12_no_window": 12,
    }
    report = {
        "note": (
            "无整点8分钟限制：每根1H开盘只要有空位且仍在Top3→gate即可开仓；"
            "出场仍 TP3%/SL10%/maxhold24h；仓位=eq*0.95/slots；cool/deny 同现网。"
        ),
        "equity0": bt.EQ0,
        "lever": bt.LEVER,
        "tp": a6.TP,
        "sl": a6.SL,
        "variants": {},
    }
    lines = [
        report["note"],
        "",
        f"{'var':>22} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>12} "
        f"{'1y_dd':>7} {'1y_ret%':>10} {'ent':>6} tp/sl/mh blew",
    ]
    print(lines[-1], flush=True)

    for name, slots in variants.items():
        block = {}
        for lab, days in windows:
            t0 = last - days * bt.DAY_MS
            block[lab] = a6.simulate_6slot(
                maps,
                stamps,
                deny,
                cool=True,
                t0=t0,
                t1=last + 1,
                max_slots=slots,
                tp=a6.TP,
                sl=a6.SL,
                max_hold_h=a6.MAX_HOLD_H,
            )
        report["variants"][name] = block
        y = block["1y"]
        row = (
            f"{name:>22} {block['1m']['pnl']:+10.1f} {block['3m']['pnl']:+10.1f} "
            f"{block['6m']['pnl']:+10.1f} {y['pnl']:+12.1f} "
            f"{y['dd']:7.1f} {y['ret_pct']:10.1f} {y['n_enter']:6d} "
            f"{y['n_tp']}/{y['n_sl']}/{y['n_maxhold']} {y['blew']}"
        )
        print(row, flush=True)
        lines.append(row)
        lines.append(
            f"  1y eq_end={y['equity_end']} min_eq={y['min_eq']} "
            f"win%={y['win_exit_pct']} cool_skip={y['n_skip_cool']} range={y['range']}"
        )

    # highlight 12slot 1y
    y12 = report["variants"]["slots12_no_window"]["1y"]
    y6 = report["variants"]["slots6_no_window"]["1y"]
    REC.write_text(
        json.dumps(
            {
                "name": "F_12slot_no_entry_window",
                "live": False,
                "change_vs_live": [
                    "取消整点后仅8分钟可开仓 → 每小时只要有空位就可开",
                    "max_slots 6 → 12（单仓保证金 ≈ 权益*0.95/12）",
                ],
                "keep": ["TP3%", "SL10%", "Top3→gate", "cool≥40%", "deny", "lever5", "maxhold24h"],
                "backtest_1y": y12,
                "compare_6slot_1y": y6,
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n1y slots12", y12, flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
