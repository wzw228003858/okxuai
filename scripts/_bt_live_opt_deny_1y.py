#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网 deny opt_v3 · 近1年 · 固定+复利。"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_TXT = OUT_DIR / "live_opt_deny_1y_500.txt"
OUT_CSV = OUT_DIR / "live_opt_deny_1y_500_daily.csv"
OUT_JSON = OUT_DIR / "live_opt_deny_1y_500.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365


def _session_budget(base_eq: float, hour: int, day: str, day_used: dict[str, float]) -> float:
    n_win = 2 if int(hour) == 0 else 1
    budget = max(0.0, float(base_eq) * FRAC) / float(n_win)
    if int(hour) == 1:
        leftover = max(0.0, float(base_eq) * FRAC - float(day_used.get(day) or 0.0))
        budget = min(budget, leftover)
    return budget


def main() -> int:
    deny = set(
        json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    )
    uni = [
        x["instId"]
        for x in json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    ]
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    print(f"panel={len(panel)} deny={len(deny)}", flush=True)
    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    def simulate(compound: bool) -> dict:
        wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in deny]
        by_ts: dict[int, list] = defaultdict(list)
        for x in wlegs:
            by_ts[x["ts"]].append(x)
        eq = float(EQ0)
        peak = eq
        min_eq = eq
        max_dd = 0.0
        recent: list[float] = []
        day_used: dict[str, float] = {}
        n_tr = n_sk = 0
        blew = False
        names: set[str] = set()
        by_day: dict[str, list] = defaultdict(list)

        for ts in sorted(by_ts):
            grp = by_ts[ts]
            if compound and eq < 50:
                blew = True
                break
            n_sl = 0
            rets = []
            for x in grp:
                ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
                ret = max(-0.25, min(0.25, ret))
                rets.append(ret)
                n_sl += int(reason == "sl")
                names.add(x["inst"])
            sl_frac = n_sl / len(grp)
            past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
            recent.append(sl_frac)
            day = grp[0]["day"]
            hour = int(grp[0].get("bj_hour") or 0)
            coins = ",".join(x["inst"].split("-")[0] for x in grp)
            if past5 is not None and past5 >= COOL:
                n_sk += 1
                by_day[day].append(
                    {"action": "cool_skip", "pnl": 0.0, "eq": eq, "hour": hour, "coins": coins}
                )
                continue
            n_tr += 1
            base_eq = eq if compound else EQ0
            session_budget = _session_budget(base_eq, hour, day, day_used)
            margin = session_budget / max(len(grp), 1)
            notional = margin * LEVER
            pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
            day_used[day] = float(day_used.get(day) or 0.0) + session_budget
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
            by_day[day].append(
                {"action": "trade", "pnl": pnl, "eq": eq, "hour": hour, "coins": coins}
            )
            if compound and eq <= 0:
                blew = True
                eq = 0.0
                break

        # calendar daily
        d0d = datetime.fromtimestamp(t0 / 1000, tz=BJ).date()
        d1d = datetime.fromtimestamp(t1 / 1000, tz=BJ).date()
        daily = []
        eq_c = float(EQ0)
        cur = d0d
        while cur < d1d:
            ds = cur.isoformat()
            sess = by_day.get(ds) or []
            day_pnl = sum(float(s["pnl"]) for s in sess)
            if sess:
                eq_c = float(sess[-1]["eq"])
            daily.append(
                {
                    "day": ds,
                    "pnl": round(day_pnl, 4),
                    "eq_close": round(eq_c, 4),
                    "n_trade_sess": sum(1 for s in sess if s["action"] == "trade"),
                    "n_cool_skip": sum(1 for s in sess if s["action"] == "cool_skip"),
                    "coins_opened": ",".join(
                        s["coins"] for s in sess if s["action"] == "trade"
                    ),
                }
            )
            cur += timedelta(days=1)

        return {
            "equity_end": round(eq, 2),
            "pnl": round(eq - EQ0, 2),
            "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
            "dd": round(max_dd, 2),
            "min_eq": round(min_eq, 2),
            "peak": round(peak, 2),
            "n_tr": n_tr,
            "n_sk": n_sk,
            "n_legs": len(wlegs),
            "n_names": len(names),
            "blew": blew,
            "daily": daily,
        }

    fix = simulate(False)
    comp = simulate(True)

    def fmt(r: dict, tag: str) -> str:
        return (
            f"{tag:<8} end={r['equity_end']:>14.2f} pnl={r['pnl']:>+14.2f} "
            f"ret={r['ret_pct']:>+10.1f}% DD={r['dd']:6.2f}% min={r['min_eq']:8.2f} "
            f"tr={r['n_tr']:3d} sk={r['n_sk']:3d} legs={r['n_legs']:4d} "
            f"names={r['n_names']:3d} blew={r['blew']}"
        )

    lines = [
        f"现网 deny opt_v3 · 近1年 · seed={EQ0}",
        f"窗口 {d0} → {d1}",
        f"deny_n={len(deny)} 规则: 全市场1H Top3→gate 5x SL10% cool≥40%影子 deny_skip H00÷2 H01÷1",
        fmt(fix, "fixed"),
        fmt(comp, "compound"),
    ]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with OUT_CSV.open("w", encoding="utf-8") as f:
        f.write("day,pnl,eq_close,n_trade_sess,n_cool_skip,coins_opened\n")
        for r in comp["daily"]:
            f.write(
                f"{r['day']},{r['pnl']},{r['eq_close']},{r['n_trade_sess']},"
                f"{r['n_cool_skip']},{r['coins_opened']}\n"
            )
    OUT_JSON.write_text(
        json.dumps(
            {
                "window": {"start": d0, "end": d1},
                "eq0": EQ0,
                "deny_n": len(deny),
                "fixed": {k: v for k, v in fix.items() if k != "daily"},
                "compound": {k: v for k, v in comp.items() if k != "daily"},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_CSV}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
