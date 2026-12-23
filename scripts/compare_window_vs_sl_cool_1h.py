#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""有窗 vs 无窗+止损后冷却1小时.

with_window: 止盈/止损后都等下一小时
no_window_sl_cool_1h: 止盈可按触发价同小时再开；任一口 SL 后 1 小时内不开新仓
deny OFF; compound equity*0.95/6
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
import retest_no_window_tp_minpath as nw  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "compare_window_vs_sl_cool_1h.json"
REC = ROOT / "runs" / "recommend_window_vs_sl_cool_1h.json"


def main() -> int:
    print("loading wide 1H panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    t0 = last - 365 * bt.DAY_MS
    m1 = nw.M1Cache()
    modes = ("with_window", "no_window_sl_cool_1h")
    print(
        "1y | with_window vs no_window + per-coin SL cooldown 1h | deny=OFF | eq*0.95/6",
        flush=True,
    )
    row = {}
    for mode in modes:
        print(f"\n=== {mode} ===", flush=True)
        r = nw.simulate(
            maps,
            stamps,
            mode=mode,
            m1=m1 if mode == "no_window_sl_cool_1h" else None,
            cool=True,
            t0=t0,
            t1=last + 1,
        )
        row[mode] = nw._pack(r)
        print(
            f"  pnl={r['pnl']:+.1f} dd={r['dd']:.1f} ent={r['n_enter']} "
            f"tp={r['n_tp']} sl={r['n_sl']} mid={r['n_refill_mid']} "
            f"skip_sl1h={r.get('n_skip_sl_cool', 0)} "
            f"m1_fetch={r.get('m1_fetch', 0)} fail={r.get('m1_fail', 0)}",
            flush=True,
        )
    w, s = row["with_window"], row["no_window_sl_cool_1h"]
    verdict = (
        f"1y with_window pnl={w['pnl']:+.1f} dd={w['dd']:.1f} ent={w['n_enter']} | "
        f"no_window_sl_cool_1h pnl={s['pnl']:+.1f} dd={s['dd']:.1f} ent={s['n_enter']} "
        f"mid={s['n_refill_mid']} skip_sl1h={s.get('n_skip_sl_cool', 0)} | "
        f"Δpnl={s['pnl']-w['pnl']:+.1f}"
    )
    print("\n" + verdict, flush=True)
    report = {
        "deny": False,
        "sizing": "equity*0.95/6 compound",
        "rules": {
            "with_window": "止盈/止损后都等下一小时",
            "no_window_sl_cool_1h": "止盈可同小时按触发价再开；某币 SL 后 1 小时内不重开该币，其它币照开",
        },
        "fixed_last_1y": row,
        "m1": {"fetch": m1.n_fetch, "hit": m1.n_hit, "fail": m1.n_fail},
        "verdict": verdict,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
