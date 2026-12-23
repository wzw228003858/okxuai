#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Which BJ entry hour is most profitable — live-parity, NO look-ahead.

For each BJ hour h in 0..23:
  entry at open of that hour
  rank = open(H)/open(H-24h) Top3 losers → gates + deny
  hold to next same BJ hour (~24h)
  compound eq*0.95 (single window/day), cool+shadow, 5x SL10%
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

OUT = ROOT / "runs" / "bt_flows" / "live_best_entry_hour.json"
TXT = ROOT / "runs" / "bt_flows" / "live_best_entry_hour.txt"


def build_hour_sessions(
    panel, deny: set[str], bj_hour: int, *, min_ts: int | None = None
) -> list[bt.Sess]:
    maps = bt._maps(panel)
    stamps_set: set[int] = set()
    for m in maps.values():
        for ts in m:
            if min_ts is not None and ts < min_ts:
                continue
            dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
            if dt.hour == bj_hour and dt.minute == 0:
                stamps_set.add(ts)
    stamps = sorted(stamps_set)
    out: list[bt.Sess] = []
    for i, ts in enumerate(stamps):
        if i + 1 >= len(stamps):
            break
        exit_ts = stamps[i + 1]
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        board = bt.board_open24(maps, ts)
        picks = bt.pick_topn_then_gate(board, maps, ts, exit_ts, deny)
        out.append(
            bt.Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=bj_hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    old_nwin = bt.N_WIN
    bt.N_WIN = 1

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"Best BJ entry hour | NO look-ahead open24 | COMPOUND cool-shadow | "
        f"insts={len(panel)} deny={len(deny)}",
        flush=True,
    )

    report = {
        "live": False,
        "lookahead": False,
        "rank": "open(H)/open(H-24h) Top3 losers→gate",
        "hold": "next same BJ hour ~24h",
        "sizing": "COMPOUND eq*0.95 (N_WIN=1)",
        "cool_shadow": True,
        "hours": {},
    }

    rows = []
    hdr = (
        f"{'BJ':>4} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>12} "
        f"{'1y_eq':>10} {'dd':>7} {'tr':>5} {'cool':>5} blew"
    )
    print(hdr, flush=True)
    lines = [
        "现网无前视：各 BJ 整点开窗盈利对比",
        "open24跌幅Top3→gate deny cool+shadow 持仓至次日同时 ~24h 复利",
        hdr,
    ]

    # only need ~400d for 1y windows (+buffer)
    maps0 = bt._maps(panel)
    last_ts = max(max(m) for m in maps0.values() if m)
    min_ts = last_ts - 400 * bt.DAY_MS

    try:
        for h in range(24):
            print(f"building BJ{h:02d}…", flush=True)
            sess = build_hour_sessions(panel, deny, h, min_ts=min_ts)
            block = {}
            for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
                block[lab] = hold.windowize(sess, n, cool=True)
            report["hours"][f"BJ{h:02d}"] = block
            r1, r3, r6, rY = block["1m"], block["3m"], block["6m"], block["1y"]
            row = (
                f"{h:4d} {r1.get('pnl', 0):+10.1f} {r3.get('pnl', 0):+10.1f} "
                f"{r6.get('pnl', 0):+10.1f} {rY.get('pnl', 0):+12.1f} "
                f"{rY.get('equity_end', 0):10.1f} {rY.get('dd', 0):7.1f} "
                f"{rY.get('n_trade_sessions', 0):5d} {rY.get('n_skip_cool', 0):5d} "
                f"{rY.get('blew')}"
            )
            print(row, flush=True)
            lines.append(row)
            rows.append(
                {
                    "bj_hour": h,
                    "pnl_1y": rY.get("pnl", 0),
                    "eq_1y": rY.get("equity_end", 0),
                    "ret_1y": rY.get("ret_pct", 0),
                    "dd_1y": rY.get("dd", 0),
                    "tr_1y": rY.get("n_trade_sessions", 0),
                    "pnl_3m": r3.get("pnl", 0),
                    "pnl_1m": r1.get("pnl", 0),
                }
            )
    finally:
        bt.N_WIN = old_nwin

    ranked = sorted(rows, key=lambda x: -x["pnl_1y"])
    report["rank_by_1y_pnl"] = ranked
    report["best_1y"] = ranked[0] if ranked else None
    report["worst_1y"] = ranked[-1] if ranked else None

    lines.append("\n## rank by 1y pnl (best→worst)")
    print("\n## rank by 1y pnl", flush=True)
    for i, r in enumerate(ranked, 1):
        s = (
            f"{i:2d}. BJ{r['bj_hour']:02d}  1y_pnl={r['pnl_1y']:+.1f} "
            f"eq={r['eq_1y']:.1f} dd={r['dd_1y']:.1f} tr={r['tr_1y']} "
            f"| 3m={r['pnl_3m']:+.1f} 1m={r['pnl_1m']:+.1f}"
        )
        print(s, flush=True)
        lines.append(s)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
