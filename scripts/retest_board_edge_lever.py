#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Retest best filtered board edge at higher levers. Backtest only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402

OUT = ROOT / "runs" / "retest_board_edge_lever.json"
REC = ROOT / "runs" / "recommend_board_edge.json"

GATES = {"skip_btc_up": True, "min_disp": 0.08}
KIND = "ls_longgain_shortlose"
TOP_N = 5
HOUR = 1
LEVERS = (2, 3, 5, 8, 10)


def dump_with_lever(snaps, lever: float):
    """Rebuild day_pnl at given lever (same gates applied later)."""
    # temporarily patch module lever used in leg_pnl
    old = diag.LEVER
    diag.LEVER = lever
    try:
        return diag.dump_trades(snaps, KIND, TOP_N)
    finally:
        diag.LEVER = old


def main() -> int:
    panel = diag.load_panel()
    snaps = bj.build_snaps(panel, bj_hour=HOUR, min_day_vol=diag.MIN_DAY)
    print(f"snaps={len(snaps)} panel={len(panel)} gates={GATES}", flush=True)

    rows = []
    for lev in LEVERS:
        trades = dump_with_lever(snaps, lev)
        # worst single day among kept
        kept_pnls = [t["day_pnl"] for t in trades if diag.apply_gate(t, GATES)]
        worst = min(kept_pnls) if kept_pnls else 0
        best_d = max(kept_pnls) if kept_pnls else 0
        wins = {}
        for d in (30, 60, 90, 180):
            # run_gated uses precomputed day_pnl already at this lever
            wins[f"{d}d"] = diag.run_gated(diag.window_trades(trades, d), GATES)
        segs = diag.segs(trades, GATES)
        # ruin-ish: equity ever <= 0.2 * EQ0
        eq = diag.EQ0
        floor_hits = 0
        for t in trades:
            if not diag.apply_gate(t, GATES):
                continue
            eq += t["day_pnl"]
            if eq <= diag.EQ0 * 0.2:
                floor_hits += 1
                break
        row = {
            "lever": lev,
            "windows": wins,
            "segments": segs,
            "worst_day": round(worst, 2),
            "best_day": round(best_d, 2),
            "worst_day_pct_of_500": round(worst / diag.EQ0 * 100, 1),
            "hit_20pct_equity_floor": floor_hits > 0,
            "notional_total": round(diag.EQ0 * lev, 2),
            "margin_per_leg": round(diag.EQ0 / (TOP_N * 2), 2),  # 5 long + 5 short
        }
        # fix margin note: top5 long + top5 short = up to 10 legs
        rows.append(row)
        w = wins["180d"]
        print(
            f"lev={lev:2d}x 180d pnl={w['pnl']:8.1f} dd={w['dd']:6.2f}% win={w['win']:5.1f}% "
            f"n={w['n']} segs={segs['green_segs']} worst_day={worst:.1f}U "
            f"({worst/diag.EQ0*100:.1f}% of bank) floor20%={row['hit_20pct_equity_floor']}",
            flush=True,
        )

    # recommendation: max lever with segs all green, dd180<=35, no floor hit, worst_day > -40% bank
    pick = None
    for r in rows:
        w = r["windows"]["180d"]
        segs_ok = r["segments"]["green_segs"].startswith(
            r["segments"]["green_segs"].split("/")[1] + "/"
        ) if False else False
        # parse 6/6
        g, n = r["segments"]["green_segs"].split("/")
        all_green = g == n
        if (
            all_green
            and w["pnl"] > 0
            and w["dd"] <= 35
            and not r["hit_20pct_equity_floor"]
            and r["worst_day_pct_of_500"] > -45
        ):
            pick = r
    if pick is None:
        # relax dd to 40
        for r in reversed(rows):
            g, n = r["segments"]["green_segs"].split("/")
            w = r["windows"]["180d"]
            if g == n and w["pnl"] > 0 and w["dd"] <= 45 and not r["hit_20pct_equity_floor"]:
                pick = r
                break
    if pick is None:
        pick = rows[0]

    report = {
        "strategy": {
            "bj_hour": HOUR,
            "kind": KIND,
            "top_n": TOP_N,
            "gates": GATES,
            "equity0": diag.EQ0,
        },
        "levers": rows,
        "pick": pick,
        "note": "固定500U本金；名义仓位=本金×杠杆；多空最多10条腿均分保证金。PnL约随杠杆放大，回撤%近似同比例放大路径风险。",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # patch recommend
    if REC.exists():
        rec = json.loads(REC.read_text(encoding="utf-8"))
    else:
        rec = {}
    rec["leverage_retest"] = {
        "detail": str(OUT),
        "table": [
            {
                "lever": r["lever"],
                "pnl_180": r["windows"]["180d"]["pnl"],
                "dd_180": r["windows"]["180d"]["dd"],
                "segs": r["segments"]["green_segs"],
                "worst_day": r["worst_day"],
                "floor20": r["hit_20pct_equity_floor"],
            }
            for r in rows
        ],
        "suggest_lever": pick["lever"],
        "suggest_reason": (
            f"180d pnl={pick['windows']['180d']['pnl']} dd={pick['windows']['180d']['dd']} "
            f"segs={pick['segments']['green_segs']} worst_day={pick['worst_day']}U"
        ),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nSUGGEST", pick["lever"], "x", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
