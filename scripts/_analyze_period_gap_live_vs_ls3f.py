#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Why last1y vs 2021→now diverge for live vs s2_m10_ls3f."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"


def load(p: Path) -> list[dict]:
    rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
    keys = list(rows[0].keys())

    def g(r, *cs):
        for k in keys:
            for c in cs:
                if c.lower() in k.lower() or c in k:
                    return r[k]
        return None

    out = []
    for r in rows:
        day = str(g(r, "日期", "day") or "")

        def f(*cs, d=0.0):
            try:
                return float(g(r, *cs) or d)
            except Exception:
                return d

        out.append(
            {
                "day": day,
                "pnl": f("当日盈亏", "day_pnl"),
                "mtm": f("市值权益", "mtm"),
                "ret": f("当日收益率", "day_ret"),
                "ent": int(f("当日开仓", "n_enter")),
                "tp": int(f("当日止盈", "n_tp")),
                "sl": int(f("当日止损", "n_sl")),
            }
        )
    return out


def year_pnl(ser):
    y = defaultdict(float)
    for x in ser:
        y[x["day"][:4]] += x["pnl"]
    return {k: round(v, 1) for k, v in sorted(y.items())}


def monthly(ser):
    m = defaultdict(float)
    for x in ser:
        m[x["day"][:7]] += x["pnl"]
    return m


def main() -> None:
    live = load(FLOW / "live_melt17_last1y_coarse_eq500_daily.csv")
    ls3 = load(FLOW / "s2_m10_ls3f_last1y_coarse_eq500_daily.csv")
    ls5_21 = load(FLOW / "live_s2_m10_ls5_2021now_coarse_eq500_daily.csv")
    tj = json.loads(
        (FLOW / "live_s2_m10_ls_tighten_2021now_coarse_eq500.json").read_text(
            encoding="utf-8"
        )
    )
    by = {r["label"]: r for r in tj["rows"]}

    print("=== A) 2021→now headline (s2 family) ===")
    for lab in ("s2_m10", "s2_m10_ls5", "s2_m10_ls3f"):
        r = by[lab]
        print(
            lab,
            "dd",
            r["dd"],
            "pnl",
            r["pnl"],
            "ye",
            r.get("year_end"),
        )

    print("\n=== B) last1y head-to-head (seed 500) ===")
    print(
        "live",
        "pnl",
        461930,
        "dd61.9 long0",
        "ls3f",
        "pnl",
        145615,
        "dd64.6",
        f"long_share={2931/8690*100:.0f}%",
    )

    ml, ms = monthly(live), monthly(ls3)
    keys = sorted(set(ml) | set(ms))
    diffs = sorted(((k, ms[k] - ml[k]) for k in keys), key=lambda x: x[1])
    print("\n=== C) months where ls3f loses most vs live ===")
    for k, d in diffs[:6]:
        print(f"  {k} live={ml[k]:+.0f} ls3f={ms[k]:+.0f} diff={d:+.0f}")
    print("months where ls3f beats live:")
    for k, d in diffs[-4:]:
        print(f"  {k} live={ml[k]:+.0f} ls3f={ms[k]:+.0f} diff={d:+.0f}")

    # ls5 2021 series: contribution by year to total pnl
    yp = year_pnl(ls5_21)
    total = sum(yp.values()) or 1
    print("\n=== D) s2_m10_ls5 2021→now pnl by year (path dependence) ===")
    for y, v in yp.items():
        print(f"  {y}: {v:+.0f}  share={100*v/total:.1f}%")

    # last1y slice of ls5 path (continuation, not reseed)
    sl = [x for x in ls5_21 if x["day"] >= "2025-08-28"]
    if sl:
        peak = 0.0
        maxdd = 0.0
        for x in sl:
            peak = max(peak, x["mtm"])
            if peak > 0:
                maxdd = max(maxdd, (peak - x["mtm"]) / peak * 100)
        print("\n=== E) same last1y calendar on CONTINUED ls5 book (not reseed500) ===")
        print(
            f"  start_mtm={sl[0]['mtm']:.0f} end={sl[-1]['mtm']:.0f} "
            f"pnl={sum(x['pnl'] for x in sl):+.0f} dd_in_window={maxdd:.1f}%"
        )
        print(
            "  note: reseed-500 last1y ls3f end~146k; continued book is "
            "already huge — absolute $ not comparable"
        )

    # early years: melt17 historically weak (from prior run memory) — check if we have melt17 2021 daily
    melt21 = FLOW / "live_melt17_trend_side_2021now_coarse_eq500_daily.csv"
    # that's trend_side not melt. Look for melt only 2021
    for cand in FLOW.glob("*melt17*2021*daily*.csv"):
        print("found", cand.name)

    print("\n=== F) mechanism summary ===")
    print(
        "1) 2021→now 'win' for ls3f is mostly surviving 21-22 + compound in 23-25;\n"
        "   early-year DD cut makes later equity base larger → headline pnl huge.\n"
        "2) last1y live short-only crush board works unusually well (0 longs);\n"
        "   ls3f still opens ~34% longs + tighter melt/soft/ls → caps upside.\n"
        "3) Selecting on 2021→now DD then checking last1y is partly OOS;\n"
        "   regimes differ (trend_dir helps bear/bull transitions historically,\n"
        "   recent year favors pure short)."
    )


if __name__ == "__main__":
    main()
