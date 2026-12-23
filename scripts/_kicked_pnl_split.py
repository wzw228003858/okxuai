#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Profit vs loss of kicked high-SL-rate names (path-independent fixed margin)."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

SL = 0.10
MIN_N = 3
MAX_R = 0.40
FEE = 0.0005
LEVER = 5.0
MARGIN = 100.0  # fixed per leg for fair sum


def stats(rows: list[dict], title: str) -> None:
    win = [r for r in rows if r["pnl"] > 0]
    lose = [r for r in rows if r["pnl"] <= 0]
    sl = [r for r in rows if r["exit"] == "sl"]
    eod_w = [r for r in rows if r["exit"] != "sl" and r["pnl"] > 0]
    eod_l = [r for r in rows if r["exit"] != "sl" and r["pnl"] <= 0]
    sum_win = sum(r["pnl"] for r in win)
    sum_lose = sum(r["pnl"] for r in lose)
    print(f"=== {title} ===")
    print(f"legs={len(rows)} win={len(win)} lose={len(lose)} sl={len(sl)}")
    print(
        f"sum_profit={sum_win:.1f}  sum_loss={sum_lose:.1f}  "
        f"net={sum_win + sum_lose:.1f}"
    )
    print(f"  SL pnl={sum(r['pnl'] for r in sl):.1f} (n={len(sl)})")
    print(f"  eod winners pnl={sum(r['pnl'] for r in eod_w):.1f} (n={len(eod_w)})")
    print(f"  eod losers  pnl={sum(r['pnl'] for r in eod_l):.1f} (n={len(eod_l)})")
    if sum_win or sum_lose:
        # which side larger in absolute terms
        if abs(sum_lose) > sum_win:
            print(
                f"  => LOSS larger by {abs(sum_lose) - sum_win:.1f} "
                f"(loss/profit ratio={abs(sum_lose) / sum_win:.2f}x)"
                if sum_win
                else "  => only losses"
            )
        else:
            print(
                f"  => PROFIT larger by {sum_win - abs(sum_lose):.1f} "
                f"(profit/loss ratio={sum_win / abs(sum_lose):.2f}x)"
                if sum_lose
                else "  => only profits"
            )
    by: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0, "sl": 0, "win": 0})
    for r in rows:
        b = by[r["inst"]]
        b["n"] += 1
        b["pnl"] += r["pnl"]
        b["sl"] += int(r["exit"] == "sl")
        b["win"] += int(r["pnl"] > 0)
    print("by inst:")
    for inst, b in sorted(by.items(), key=lambda kv: kv[1]["pnl"]):
        print(
            f"  {inst:22s} n={b['n']:3d} sl={b['sl']:2d} win={b['win']:2d} "
            f"pnl={b['pnl']:8.1f}"
        )


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    raw = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        raw.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))

    hist: dict[str, dict] = defaultdict(lambda: {"n": 0, "sl": 0})
    dropped: list[dict] = []
    kept: list[dict] = []
    for x in sorted(raw, key=lambda z: (z["ts"], z["inst"])):
        h = hist[x["inst"]]
        rate = (h["sl"] / h["n"]) if h["n"] >= MIN_N else None
        kick = rate is not None and rate >= MAX_R
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        notional = MARGIN * LEVER
        pnl = notional * ret - notional * FEE * 2
        row = {
            **x,
            "exit": reason,
            "ret": ret,
            "pnl": pnl,
            "past_n": h["n"],
            "past_sl_rate": rate,
        }
        (dropped if kick else kept).append(row)
        h["n"] += 1
        h["sl"] += int(reason == "sl")

    print(f"sizing: fixed margin={MARGIN}U/leg lever={LEVER}x (path-independent)")
    print(f"filter: past_sl>={MAX_R:.0%} n>={MIN_N}")
    print(f"dropped={len(dropped)} kept={len(kept)}\n")
    stats(dropped, "KICKED dangerous coins")
    print()
    stats(kept, "KEPT (for reference)")

    days = sorted({x["day"] for x in raw})
    for n, lab in ((90, "3m"), (180, "6m")):
        keepd = set(days[-n:] if len(days) > n else days)
        drows = [r for r in dropped if r["day"] in keepd]
        print()
        stats(drows, f"KICKED in {lab} window")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
