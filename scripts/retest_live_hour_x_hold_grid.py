#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Grid: BJ entry hour × hold hours — live-parity NO look-ahead (fast).

Board computed once per entry stamp; paths vary by hold.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_hour_x_hold_grid.json"
TXT = ROOT / "runs" / "bt_flows" / "live_hour_x_hold_grid.txt"

HOLD_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)


def candidates_at(
    maps, ts: int, deny: set[str]
) -> list[tuple[str, float]]:
    """(inst, rank_ret) Top3→gate without path."""
    board = bt.board_open24(maps, ts)
    rets = board["rets"]
    vols = board["vols"]
    if len(rets) < 8:
        return []
    vals = list(rets.values())
    if max(vals) - min(vals) < bt.GATES["min_disp"]:
        return []
    out = []
    for inst, rr in sorted(rets.items(), key=lambda x: x[1])[: bt.TOP_N]:
        if inst in deny:
            continue
        ar = abs(rr)
        if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < bt.GATES["min_vol"]:
            continue
        if ts not in (maps.get(inst) or {}):
            continue
        out.append((inst, rr))
    return out


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    old = bt.N_WIN
    bt.N_WIN = 1

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    last_ts = max(max(m) for m in maps.values() if m)
    min_ts = last_ts - 400 * bt.DAY_MS

    print(
        f"GRID BJ×hold | NO look-ahead | COMPOUND | insts={len(panel)} deny={len(deny)}",
        flush=True,
    )

    results = []
    try:
        for h in range(24):
            print(f"precompute BJ{h:02d} boards…", flush=True)
            stamps = sorted(
                {
                    ts
                    for m in maps.values()
                    for ts in m
                    if ts >= min_ts
                    and datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).hour == h
                    and datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).minute == 0
                }
            )
            pre = []
            for ts in stamps:
                cands = candidates_at(maps, ts, deny)
                dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
                pre.append((ts, dt.strftime("%Y-%m-%d"), cands))

            for hold_h in HOLD_HOURS:
                sess: list[bt.Sess] = []
                for ts, day, cands in pre:
                    exit_ts = ts + hold_h * bt.HOUR_MS
                    picks = []
                    for inst, rr in cands:
                        path = bt._path(maps, inst, ts, exit_ts)
                        if not path:
                            continue
                        o, hi, lo, c = path
                        picks.append(
                            {"inst": inst, "o": o, "h": hi, "l": lo, "c": c, "ret": rr}
                        )
                    sess.append(bt.Sess(ts, exit_ts, h, day, picks))

                r1 = hold.windowize(sess, 30, cool=True)
                r3 = hold.windowize(sess, 90, cool=True)
                rY = hold.windowize(sess, 365, cool=True)
                cell = {
                    "bj_hour": h,
                    "hold_h": hold_h,
                    "pnl_1m": r1.get("pnl", 0),
                    "pnl_3m": r3.get("pnl", 0),
                    "pnl_1y": rY.get("pnl", 0),
                    "eq_1y": rY.get("equity_end", 0),
                    "dd_1y": rY.get("dd", 0),
                    "tr_1y": rY.get("n_trade_sessions", 0),
                    "blew_1y": rY.get("blew", False),
                }
                results.append(cell)
                print(
                    f"  BJ{h:02d} hold{hold_h}H 1y={cell['pnl_1y']:+.1f} "
                    f"3m={cell['pnl_3m']:+.1f} tr={cell['tr_1y']}",
                    flush=True,
                )
    finally:
        bt.N_WIN = old

    by_1y = sorted(results, key=lambda x: -x["pnl_1y"])
    by_3m = sorted(results, key=lambda x: -x["pnl_3m"])
    best_hold_per_hour = []
    for h in range(24):
        subset = [c for c in results if c["bj_hour"] == h]
        best_hold_per_hour.append(max(subset, key=lambda x: x["pnl_1y"]))

    report = {
        "lookahead": False,
        "cells": results,
        "top10_1y": by_1y[:10],
        "top10_3m": by_3m[:10],
        "best_1y": by_1y[0],
        "best_3m": by_3m[0],
        "best_hold_per_bj_hour": sorted(
            best_hold_per_hour, key=lambda x: -x["pnl_1y"]
        ),
    }

    lines = ["无前视 GRID BJ开窗 × 持仓", "", "## TOP10 by 1y"]
    print("\n## TOP10 by 1y pnl", flush=True)
    hdr = f"{'#':>3} {'BJ':>4} {'hold':>6} {'1y':>12} {'eq':>10} {'3m':>10} {'1m':>10}"
    print(hdr, flush=True)
    lines.append(hdr)
    for i, c in enumerate(by_1y[:10], 1):
        row = (
            f"{i:3d} {c['bj_hour']:4d} {c['hold_h']:5d}H {c['pnl_1y']:+12.1f} "
            f"{c['eq_1y']:10.1f} {c['pnl_3m']:+10.1f} {c['pnl_1m']:+10.1f}"
        )
        print(row, flush=True)
        lines.append(row)

    lines.append("\n## TOP10 by 3m")
    print("\n## TOP10 by 3m pnl", flush=True)
    print(hdr, flush=True)
    lines.append(hdr)
    for i, c in enumerate(by_3m[:10], 1):
        row = (
            f"{i:3d} {c['bj_hour']:4d} {c['hold_h']:5d}H {c['pnl_1y']:+12.1f} "
            f"{c['eq_1y']:10.1f} {c['pnl_3m']:+10.1f} {c['pnl_1m']:+10.1f}"
        )
        print(row, flush=True)
        lines.append(row)

    lines.append("\n## each BJ: best hold (1y)")
    print("\n## each BJ: best hold by 1y", flush=True)
    for c in report["best_hold_per_bj_hour"]:
        row = (
            f"BJ{c['bj_hour']:02d} → hold {c['hold_h']}H | "
            f"1y={c['pnl_1y']:+.1f} eq={c['eq_1y']:.1f} 3m={c['pnl_3m']:+.1f}"
        )
        print(row, flush=True)
        lines.append(row)

    # which hold_h wins most often as best-per-hour
    from collections import Counter

    cnt = Counter(c["hold_h"] for c in best_hold_per_hour)
    lines.append(f"\nhold_h win-count as best-per-hour: {dict(sorted(cnt.items()))}")
    print(lines[-1], flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
