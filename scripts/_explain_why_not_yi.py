#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Explain why look-ahead+deny+cool isn't 亿 in current engine; compare settle styles."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import retest_F_approx123 as approx  # noqa: E402
import retest_F_live_now as bt  # noqa: E402


def old_style_instant(sess, *, days: int | None, cool: bool) -> dict:
    legs = []
    for s in sess:
        for p in s.picks:
            legs.append({**p, "ts": s.ts, "day": s.day})
    if days:
        cut = sess[-1].ts - days * bt.DAY_MS
        legs = [x for x in legs if x["ts"] >= cut]
    by: dict[int, list] = defaultdict(list)
    for x in legs:
        by[x["ts"]].append(x)
    eq = 500.0
    peak = eq
    min_eq = eq
    recent: list[float] = []
    n_tr = n_sk = 0
    for ts in sorted(by):
        grp = by[ts]
        if eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", bt.SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl)
        if cool and past5 is not None and past5 >= bt.COOL_PAST5:
            n_sk += 1
            continue
        n_tr += 1
        margin = eq * bt.EQUITY_FRAC / bt.N_WIN / len(grp)
        pnl = sum(margin * bt.LEVER * r - margin * bt.LEVER * bt.FEE * 2 for r in rets)
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if eq <= 0:
            eq = 0.0
            break
    return {
        "equity_end": round(eq, 1),
        "peak": round(peak, 1),
        "min_eq": round(min_eq, 1),
        "n_trade": n_tr,
        "n_cool": n_sk,
    }


def main() -> int:
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print("building look-ahead sessions…", flush=True)
    sess = approx.build_mode(panel, mode="C_lookahead_open", deny=deny)

    print("\n1) CURRENT engine (24h overlap lock) + cool SHADOW fix:", flush=True)
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        r = bt.windowize(sess, n, cool=True)
        print(
            f"  {lab} eq={r['equity_end']:.1f} pnl={r['pnl']:+.1f} "
            f"tr={r['n_trade_sessions']} cool={r['n_skip_cool']}",
            flush=True,
        )
    full = bt.simulate_live(sess, cool=True)
    print(
        f"  full eq={full['equity_end']:.1f} pnl={full['pnl']:+.1f} "
        f"tr={full['n_trade_sessions']} cool={full['n_skip_cool']}",
        flush=True,
    )

    print("\n2) OLD 亿-style booking: instant full-path PnL at entry (no margin lock):", flush=True)
    for days, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y"), (None, "full")):
        r = old_style_instant(sess, days=days, cool=True)
        print(
            f"  {lab} end={r['equity_end']:.1f} peak={r['peak']:.1f} "
            f"tr={r['n_trade']} cool={r['n_cool']}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
