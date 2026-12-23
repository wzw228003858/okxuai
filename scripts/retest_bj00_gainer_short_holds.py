#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BJ 00 only: short Top3 *gainers* (涨幅榜), compare hold hours.

Entry @ BJ 00 open:
  rank = open(H)/open(H-24h) highest (gainers)
  Top3 → same gates (disp/vol/abs_ret) + deny
  side = short
Hold: 1/2/3/4/6/8/12/24H exit at open(entry+N)
Compound + cool shadow; no look-ahead.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "bj00_gainer_short_holds.json"
TXT = ROOT / "runs" / "bt_flows" / "bj00_gainer_short_holds.txt"

HOLD_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)


def pick_top_gainers_then_gate(
    board: dict,
    maps,
    ts: int,
    exit_ts: int,
    deny: set[str],
) -> list[dict]:
    rets = board["rets"]
    vols = board["vols"]
    if len(rets) < 8:
        return []
    vals = list(rets.values())
    if max(vals) - min(vals) < bt.GATES["min_disp"]:
        return []
    # Top3 *gainers* (highest ret)
    gainers = sorted(rets.items(), key=lambda x: x[1], reverse=True)[: bt.TOP_N]
    picks: list[dict] = []
    for inst, rr in gainers:
        if inst in deny:
            continue
        ar = abs(rr)
        if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < bt.GATES["min_vol"]:
            continue
        path = bt._path(maps, inst, ts, exit_ts)
        if not path:
            continue
        o, h, l, c = path
        picks.append({"inst": inst, "o": o, "h": h, "l": l, "c": c, "ret": rr})
    return picks


def build_sessions(
    panel, deny: set[str], *, hold_h: int
) -> list[bt.Sess]:
    maps = bt._maps(panel)
    # only BJ hour 0
    stamps = []
    for ts in bt._session_stamps(maps):
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        if dt.hour == 0:
            stamps.append(ts)
    out: list[bt.Sess] = []
    for ts in stamps:
        exit_ts = ts + hold_h * bt.HOUR_MS
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        board = bt.board_open24(maps, ts)
        picks = pick_top_gainers_then_gate(board, maps, ts, exit_ts, deny)
        out.append(
            bt.Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=0,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # one window per day → budget uses full day share (N_WIN=1 for this test)
    old_nwin = bt.N_WIN
    bt.N_WIN = 1

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"BJ00 涨幅榜Top3 开空 × hold hours | COMPOUND cool-shadow | "
        f"insts={len(panel)} deny={len(deny)} N_WIN=1",
        flush=True,
    )

    report = {
        "live": False,
        "name": "bj00_gainer_top3_short_holds",
        "sizing": "COMPOUND_ONLY eq*0.95/1 (single daily window)",
        "entry": "BJ00 open24 Top3 gainers→gate short",
        "cool_shadow": True,
        "lookahead": False,
        "variants": {},
    }

    hdr = (
        f"{'hold':>8} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>10} "
        f"{'1y_eq':>10} {'1y_dd':>7} {'tr':>5} blew"
    )
    print(hdr, flush=True)
    lines = [
        "BJ 0点 涨幅榜 Top3 开空 × 不同持仓",
        "rank=open24 highest Top3→gate deny cool+shadow 5x SL10%",
        hdr,
    ]

    try:
        for h in HOLD_HOURS:
            name = f"hold_{h}H"
            print(f"building {name}…", flush=True)
            sess = build_sessions(panel, deny, hold_h=h)
            block = {}
            for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
                block[lab] = hold.windowize(sess, n, cool=True)
            report["variants"][name] = block
            r1, r3, r6, rY = block["1m"], block["3m"], block["6m"], block["1y"]
            row = (
                f"{name:>8} {r1.get('pnl', 0):+10.1f} {r3.get('pnl', 0):+10.1f} "
                f"{r6.get('pnl', 0):+10.1f} {rY.get('pnl', 0):+10.1f} "
                f"{rY.get('equity_end', 0):10.1f} {rY.get('dd', 0):7.1f} "
                f"{rY.get('n_trade_sessions', 0):5d} {rY.get('blew')}"
            )
            print(row, flush=True)
            lines.append(row)
            lines.append(
                f"  range={rY.get('range')} cool={rY.get('n_skip_cool')} "
                f"min={rY.get('min_eq')} ret={rY.get('ret_pct')}%"
            )
    finally:
        bt.N_WIN = old_nwin

    # contrast: BJ00 跌幅榜 Top3 short (losers) hold 24H
    print("contrast BJ00 跌幅榜 Top3 short hold_24H…", flush=True)
    maps = bt._maps(panel)
    stamps = [
        ts
        for ts in bt._session_stamps(maps)
        if datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).hour == 0
    ]
    bt.N_WIN = 1
    try:
        sess_lose = []
        for ts in stamps:
            exit_ts = ts + 24 * bt.HOUR_MS
            dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
            board = bt.board_open24(maps, ts)
            picks = bt.pick_topn_then_gate(board, maps, ts, exit_ts, deny)
            sess_lose.append(
                bt.Sess(ts, exit_ts, 0, dt.strftime("%Y-%m-%d"), picks)
            )
        block_l = {
            lab: hold.windowize(sess_lose, n, cool=True)
            for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y"))
        }
        report["variants"]["contrast_BJ00_loser_top3_hold24H"] = block_l
        rY = block_l["1y"]
        row = (
            f"{'lose24H':>8} {block_l['1m'].get('pnl', 0):+10.1f} "
            f"{block_l['3m'].get('pnl', 0):+10.1f} {block_l['6m'].get('pnl', 0):+10.1f} "
            f"{rY.get('pnl', 0):+10.1f} {rY.get('equity_end', 0):10.1f} "
            f"{rY.get('dd', 0):7.1f} {rY.get('n_trade_sessions', 0):5d} {rY.get('blew')}"
        )
        print(row, flush=True)
        lines.append("\ncontrast 跌幅榜 Top3 开空 hold24H:")
        lines.append(row)
    finally:
        bt.N_WIN = old_nwin

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
