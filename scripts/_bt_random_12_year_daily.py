#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网复利+cool：12段随机一年样本的每日权益曲线。"""
from __future__ import annotations

import json
import random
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
OUT_JSON = ROOT / "runs" / "bt_flows" / "random_12_year_daily.json"
OUT_TXT = ROOT / "runs" / "bt_flows" / "random_12_year_daily.txt"
OUT_CSV_DIR = ROOT / "runs" / "bt_flows" / "random_12_year_daily_csv"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
N_SAMPLES = 12
SEED = 20260810
START_FLOOR = datetime(2022, 1, 1, tzinfo=BJ)
YEAR_MS = 365 * 24 * 3600 * 1000


def universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])


def load_panel(uni: list[str], min_bars: int = 200) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= min_bars:
            panel[inst] = rows
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate_daily(legs: list[dict], *, t0: int, t1: int) -> dict:
    """Compound live parity + cool; aggregate session pnl to calendar day."""
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    sessions: list[dict] = []
    blew = False

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "eq_after": round(eq, 4),
                    "n": len(grp),
                    "sl_frac": round(sl_frac, 4),
                    "past5": round(past5, 4),
                }
            )
            continue
        budget = eq * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(pnl, 4),
                "eq_after": round(eq, 4),
                "n": len(grp),
                "sl_frac": round(sl_frac, 4),
                "past5": None if past5 is None else round(past5, 4),
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    # daily aggregate over full calendar span of window
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).date()
    d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).date()
    by_day_sess: dict[str, list] = defaultdict(list)
    for s in sessions:
        by_day_sess[s["day"]].append(s)

    daily = []
    eq_cursor = float(EQ0)
    cur = d0
    while cur < d1:
        ds = cur.isoformat()
        sess = by_day_sess.get(ds) or []
        day_pnl = sum(float(s["pnl"]) for s in sess)
        n_trade = sum(1 for s in sess if s["action"] == "trade")
        n_skip = sum(1 for s in sess if s["action"] == "cool_skip")
        if sess:
            # use last session eq_after in that day
            eq_cursor = float(sess[-1]["eq_after"])
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
                "eq_close": round(eq_cursor, 4),
                "n_trade": n_trade,
                "n_cool_skip": n_skip,
                "chg_pct": round(day_pnl / (eq_cursor - day_pnl) * 100, 4)
                if (eq_cursor - day_pnl) > 1e-9
                else 0.0,
            }
        )
        if blew and eq_cursor <= 0:
            # fill remaining days flat at 0
            cur += timedelta(days=1)
            while cur < d1:
                daily.append(
                    {
                        "day": cur.isoformat(),
                        "pnl": 0.0,
                        "eq_close": 0.0,
                        "n_trade": 0,
                        "n_cool_skip": 0,
                        "chg_pct": 0.0,
                    }
                )
                cur += timedelta(days=1)
            break
        cur += timedelta(days=1)

    return {
        "equity0": EQ0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "blew": blew,
        "n_trade_sessions": sum(1 for s in sessions if s["action"] == "trade"),
        "n_cool_skip": sum(1 for s in sessions if s["action"] == "cool_skip"),
        "daily": daily,
        "sessions": sessions,
    }


def main() -> int:
    print("loading panel + legs…", flush=True)
    panel = load_panel(universe())
    legs = build_legs(panel)
    first_ts = min(x["ts"] for x in legs)
    last_ts = max(x["ts"] for x in legs)
    floor_ts = max(int(START_FLOOR.timestamp() * 1000), first_ts)
    latest_start = last_ts - YEAR_MS

    candidates: list[int] = []
    cur = datetime.fromtimestamp(floor_ts / 1000, tz=BJ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    while cur.timestamp() * 1000 <= latest_start:
        candidates.append(int(cur.timestamp() * 1000))
        cur += timedelta(days=1)

    rng = random.Random(SEED)
    starts = sorted(rng.sample(candidates, N_SAMPLES))
    print(f"samples={len(starts)}", flush=True)

    OUT_CSV_DIR.mkdir(parents=True, exist_ok=True)
    samples = []
    lines = [
        "现网实盘复利+cool · 12段随机一年 · 每日权益变化",
        f"seed={SEED} eq0={EQ0} 5x SL10% cool≥40% BJ00+01",
        f"CSV目录: {OUT_CSV_DIR}",
        "",
    ]

    for i, t0 in enumerate(starts, 1):
        t1 = t0 + YEAR_MS
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        print(f"[{i}/12] {d0} → {d1}…", flush=True)
        r = simulate_daily(legs, t0=t0, t1=t1)
        samples.append({"i": i, "start": d0, "end": d1, **{k: v for k, v in r.items() if k != "sessions"}, "sessions": r["sessions"]})

        csv_path = OUT_CSV_DIR / f"sample_{i:02d}_{d0}_{d1}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            f.write("day,pnl,eq_close,chg_pct,n_trade,n_cool_skip\n")
            for row in r["daily"]:
                f.write(
                    f"{row['day']},{row['pnl']},{row['eq_close']},{row['chg_pct']},"
                    f"{row['n_trade']},{row['n_cool_skip']}\n"
                )

        lines.append(
            f"===== 样本{i}: {d0} → {d1} | 期末={r['equity_end']:.2f} "
            f"pnl={r['pnl']:+.2f} DD={r['dd']}% min={r['min_eq']:.2f} "
            f"tr={r['n_trade_sessions']} skip={r['n_cool_skip']} blew={r['blew']} ====="
        )
        lines.append("day,pnl,eq_close,chg_pct%,n_trade,n_cool_skip")
        for row in r["daily"]:
            lines.append(
                f"{row['day']},{row['pnl']:.4f},{row['eq_close']:.4f},"
                f"{row['chg_pct']:.4f},{row['n_trade']},{row['n_cool_skip']}"
            )
        lines.append("")

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # json without huge duplication - keep daily, drop sessions to keep size manageable
    slim = []
    for s in samples:
        slim.append({k: v for k, v in s.items() if k != "sessions"})
    OUT_JSON.write_text(
        json.dumps({"seed": SEED, "equity0": EQ0, "samples": slim}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    print(f"csvs in {OUT_CSV_DIR}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
