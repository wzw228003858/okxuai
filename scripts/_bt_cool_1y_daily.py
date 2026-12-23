#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-parity 1y night board 5x + cool past5SL>=40%: dump daily equity."""
from __future__ import annotations

import csv
import json
import sys
from collections import OrderedDict, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
from _bt_soft_filters import (  # noqa: E402
    EQ0,
    LEVER,
    SL,
    build_legs,
    daily_from_sessions,
    enrich_sessions,
    simulate,
)

OUT_DIR = ROOT / "runs" / "bt_flows"


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs, snaps_by_h = build_legs(panel, (0, 1))
    enriched, _ = enrich_sessions(panel, legs, snaps_by_h)
    days = sorted({x["day"] for x in legs})
    keep = set(days[-365:] if len(days) > 365 else days)
    print(f"days={len(days)} window={min(keep)}->{max(keep)} n={len(keep)}", flush=True)

    wlegs = [x for x in legs if x["day"] in keep]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    # causal past5 inside window
    enriched_by_ts = {r["ts"]: r for r in enriched}
    recent_sl: list[float] = []
    local: dict[int, dict] = {}
    for ts in sorted(by_ts):
        er0 = enriched_by_ts.get(ts)
        if er0 is None:
            continue
        er = dict(er0)
        er["past5_sl_rate"] = (sum(recent_sl[-5:]) / 5) if len(recent_sl) >= 5 else None
        local[ts] = er
        recent_sl.append(float(er0["sl_frac"]))

    keep_pred = lambda r: not (  # noqa: E731
        r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4
    )
    r = simulate(by_ts, local, keep_pred, lever=LEVER)
    sessions = r.pop("sessions")
    daily = daily_from_sessions(sessions)

    # fill day_chg / cum
    rows = []
    peak = EQ0
    max_dd = 0.0
    for i, drow in enumerate(daily):
        eq_o = float(drow["eq_open"])
        eq_c = float(drow.get("eq_close", eq_o))
        pnl = float(drow["day_pnl"])
        chg = (eq_c / eq_o - 1.0) * 100 if eq_o > 0 else 0.0
        peak = max(peak, eq_c)
        dd = (peak - eq_c) / peak * 100 if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
        acts = drow.get("actions") or []
        n_trade = sum(1 for a in acts if a == "trade")
        n_skip = sum(1 for a in acts if a == "skip")
        rows.append(
            {
                "day": drow["day"],
                "eq_open": round(eq_o, 2),
                "day_pnl": round(pnl, 2),
                "eq_close": round(eq_c, 2),
                "day_chg_pct": round(chg, 2),
                "cum_pnl": round(eq_c - EQ0, 2),
                "cum_ret_pct": round((eq_c / EQ0 - 1.0) * 100, 2),
                "dd_pct": round(dd, 2),
                "n_sl": int(drow.get("n_sl") or 0),
                "n_trade_sess": n_trade,
                "n_cool_skip": n_skip,
                "actions": "|".join(acts),
            }
        )

    summary = {
        "name": "night_5x_cool_past5sl>=40%",
        "rules": "H00+H01 Top3 crush_short_lose gates; 5x; SL10%; equity*0.95/2; cool if past5 SL-leg avg>=40%",
        "equity0": EQ0,
        "range": f"{rows[0]['day']}->{rows[-1]['day']}" if rows else "-",
        "n_days": len(rows),
        "equity_end": r["end"],
        "pnl": r["pnl"],
        "ret_pct": r["ret"],
        "max_dd_pct": r["dd"],
        "min_eq": r["min"],
        "n_trade_sess": r["trade"],
        "n_cool_skip": r["skip"],
        "sl_rate_pct": r["sl_rate"],
        "win_sess_pct": r["win"],
        "blew": r["blew"],
    }

    csv_path = OUT_DIR / "daily_equity_night5x_cool_12m.csv"
    txt_path = OUT_DIR / "daily_equity_night5x_cool_12m.txt"
    json_path = OUT_DIR / "daily_equity_night5x_cool_12m.json"

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["day"])
        w.writeheader()
        w.writerows(rows)

    lines = [
        f"现网对齐回测：夜盘5x + 冷却 past5SL≥40%",
        f"起始权益={EQ0} 杠杆={LEVER}x SL={SL*100:.0f}% 仓位=equity*0.95/2",
        f"区间={summary['range']} 交易日={summary['n_days']}",
        f"终点={summary['equity_end']} 盈亏={summary['pnl']} 收益={summary['ret_pct']}%",
        f"最大回撤={summary['max_dd_pct']}% 最低权益={summary['min_eq']}",
        f"开仓场次={summary['n_trade_sess']} 冷却跳过={summary['n_cool_skip']} "
        f"SL率={summary['sl_rate_pct']}% 胜率(场)={summary['win_sess_pct']}% blew={summary['blew']}",
        "",
        f"{'day':12s} {'eq_open':>12s} {'day_pnl':>12s} {'eq_close':>12s} "
        f"{'chg%':>8s} {'cum_pnl':>12s} {'cum%':>10s} {'dd%':>7s} {'sl':>3s} {'tr':>2s} {'sk':>2s}",
        "-" * 110,
    ]
    for x in rows:
        lines.append(
            f"{x['day']:12s} {x['eq_open']:12.2f} {x['day_pnl']:12.2f} {x['eq_close']:12.2f} "
            f"{x['day_chg_pct']:8.2f} {x['cum_pnl']:12.2f} {x['cum_ret_pct']:10.2f} "
            f"{x['dd_pct']:7.2f} {x['n_sl']:3d} {x['n_trade_sess']:2d} {x['n_cool_skip']:2d}"
        )
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(
        json.dumps({"summary": summary, "daily": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {csv_path}", flush=True)
    print(f"wrote {txt_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
