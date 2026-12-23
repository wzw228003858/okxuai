#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dump full backtest session+leg流水 for 1m/3m/6m/1y (live parity)."""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

EQ0 = 500.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
LEVER = 5.0
OUT_DIR = ROOT / "runs" / "bt_flows"


def window_legs(legs, n_days: int):
    days_sorted = sorted({x["day"] for x in legs})
    keep = set(days_sorted[-n_days:] if len(days_sorted) > n_days else days_sorted)
    return [x for x in legs if x["day"] in keep]


def simulate_flow(legs, *, eq0: float, lever: float) -> dict:
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    sessions = []
    leg_rows = []
    sess_i = 0
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq <= 0:
            break
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        sess_pnl = 0.0
        n_sl = 0
        eq_before = eq
        for li, x in enumerate(grp, 1):
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret_c = max(-0.25, min(0.25, ret))
            notional = margin * lever
            fee = notional * FEE * 2
            pnl = notional * ret_c - fee
            sess_pnl += pnl
            n_sl += int(reason == "sl")
            leg_rows.append(
                {
                    "sess_i": sess_i + 1,
                    "day": day,
                    "hour": hour,
                    "leg_i": li,
                    "inst": x["inst"],
                    "side": "short",
                    "o": round(float(x["o"]), 8),
                    "h": round(float(x["h"]), 8),
                    "l": round(float(x["l"]), 8),
                    "c": round(float(x["c"]), 8),
                    "rank_ret": round(float(x.get("rank_ret") or 0), 6),
                    "vol": round(float(x.get("vol") or 0), 2),
                    "dispersion": round(float(x.get("dispersion") or 0), 6),
                    "ret_pct": round(ret_c * 100, 4),
                    "exit": reason,
                    "margin": round(margin, 4),
                    "notional": round(notional, 4),
                    "fee": round(fee, 4),
                    "pnl": round(pnl, 4),
                    "eq_before_sess": round(eq_before, 4),
                }
            )
        eq += sess_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        max_dd = max(max_dd, dd)
        sess_i += 1
        sessions.append(
            {
                "sess_i": sess_i,
                "day": day,
                "hour": hour,
                "n_legs": len(grp),
                "n_sl": n_sl,
                "budget": round(budget, 4),
                "margin_per_leg": round(margin, 4),
                "eq_before": round(eq_before, 4),
                "session_pnl": round(sess_pnl, 4),
                "eq_after": round(eq, 4),
                "peak": round(peak, 4),
                "dd_pct": round(dd, 4),
            }
        )
        if eq <= 0:
            eq = 0.0
            break
    return {
        "summary": {
            "equity0": eq0,
            "equity_end": round(eq, 4),
            "pnl": round(eq - eq0, 4),
            "ret_pct": round((eq - eq0) / eq0 * 100, 4) if eq0 else 0,
            "min_eq": round(min_eq, 4),
            "peak_eq": round(peak, 4),
            "max_dd_pct": round(max_dd, 4),
            "n_sessions": len(sessions),
            "n_legs": len(leg_rows),
            "n_sl": sum(s["n_sl"] for s in sessions),
            "win_sess_pct": round(
                100 * sum(1 for s in sessions if s["session_pnl"] > 0) / len(sessions), 2
            )
            if sessions
            else 0,
            "range": f"{sessions[0]['day']}->{sessions[-1]['day']}" if sessions else "-",
            "lever": lever,
            "sl": SL,
            "sizing": "equity*0.95/2 / n_legs",
        },
        "sessions": sessions,
        "legs": leg_rows,
    }


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    index = {"name": "live_parity_5x_flows", "eq0": EQ0, "lever": LEVER, "windows": {}}

    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "12m")):
        flow = simulate_flow(window_legs(legs, n), eq0=EQ0, lever=LEVER)
        base = OUT_DIR / f"flow_5x_{lab}"
        (base.with_suffix(".json")).write_text(
            json.dumps(flow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        write_csv(Path(str(base) + "_sessions.csv"), flow["sessions"])
        write_csv(Path(str(base) + "_legs.csv"), flow["legs"])
        index["windows"][lab] = {
            **flow["summary"],
            "json": str(base.with_suffix(".json").relative_to(ROOT)),
            "sessions_csv": str(Path(str(base) + "_sessions.csv").relative_to(ROOT)),
            "legs_csv": str(Path(str(base) + "_legs.csv").relative_to(ROOT)),
        }
        s = flow["summary"]
        print(
            f"{lab}: sess={s['n_sessions']} legs={s['n_legs']} "
            f"end={s['equity_end']} pnl={s['pnl']} min={s['min_eq']} "
            f"dd={s['max_dd_pct']}% {s['range']}",
            flush=True,
        )

    (OUT_DIR / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"wrote {OUT_DIR}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
