#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场打榜 + deny_skip + 复利：近1年及分段收益。"""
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
OUT_JSON = ROOT / "runs" / "bt_flows" / "deny_skip_compound.json"
OUT_TXT = ROOT / "runs" / "bt_flows" / "deny_skip_compound.txt"
OUT_DAILY = ROOT / "runs" / "bt_flows" / "deny_skip_compound_daily.csv"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200


def load_deny() -> tuple[list[str], dict]:
    p = ROOT / "runs" / "universe_wf_deny.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    return list(raw.get("instruments") or []), raw


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
    return [x["instId"] for x in items]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_legs(panel: dict) -> list[dict]:
    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate(legs: list[dict], *, t0: int, t1: int, skip: set[str], daily: bool = False) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    n_tr = n_sk = 0
    blew = False
    names: set[str] = set()
    sessions: list[dict] = []

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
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
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            sessions.append(
                {"day": day, "hour": hour, "action": "cool_skip", "pnl": 0.0, "eq_after": round(eq, 4)}
            )
            continue
        n_tr += 1
        margin = eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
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
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    out = {
        "equity0": EQ0,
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
    }
    if daily:
        by_day: dict[str, list] = defaultdict(list)
        for s in sessions:
            by_day[s["day"]].append(s)
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).date()
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).date()
        rows = []
        eq_c = float(EQ0)
        cur = d0
        while cur < d1:
            ds = cur.isoformat()
            sess = by_day.get(ds) or []
            day_pnl = sum(float(s["pnl"]) for s in sess)
            if sess:
                eq_c = float(sess[-1]["eq_after"])
            rows.append(
                {
                    "day": ds,
                    "pnl": round(day_pnl, 4),
                    "eq_close": round(eq_c, 4),
                    "n_trade": sum(1 for s in sess if s["action"] == "trade"),
                    "n_cool_skip": sum(1 for s in sess if s["action"] == "cool_skip"),
                }
            )
            cur += timedelta(days=1)
        out["daily"] = rows
    return out


def fmt(r: dict) -> str:
    return (
        f"end={r['equity_end']:>12.2f} pnl={r['pnl']:>+12.2f} "
        f"ret={r['ret_pct']:>+8.1f}% DD={r['dd']:6.2f}% min={r['min_eq']:8.2f} "
        f"tr={r['n_tr']:3d} sk={r['n_sk']:3d} legs={r['n_legs']:4d} "
        f"names={r['n_names']:3d} blew={r['blew']}"
    )


def main() -> int:
    deny, deny_meta = load_deny()
    skip = set(deny)
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)

    windows = [
        ("1y", 365),
        ("9m", 270),
        ("6m", 180),
        ("3m", 90),
        ("oos_fold0_3m", 90),  # same as latest OOS; labeled below
    ]
    # explicit OOS / train for clarity
    oos0_end = now
    oos0_start = now - timedelta(days=90)
    train0_end = oos0_start
    train0_start = train0_end - timedelta(days=180)

    print(f"deny n={len(deny)} bases={','.join(x.split('-')[0] for x in deny)}", flush=True)
    print("load panel…", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)
    legs = build_legs(panel)
    print(f"legs={len(legs)}", flush=True)

    results = {}
    lines = [
        "全市场打榜 + deny_skip + 复利",
        f"seed={EQ0} 5x SL10% cool≥40% BJ00+01 Top3→gate",
        f"deny source: universe_wf_deny.json train={deny_meta.get('train')} n={len(deny)}",
        f"deny: {', '.join(x.split('-')[0] for x in deny)}",
        "NOTE: 近1年含训练窗，有前视偏差；看 oos_3m / 分段更公允",
        "",
    ]

    for name, days in [("1y", 365), ("9m", 270), ("6m", 180), ("3m", 90)]:
        t0 = int((now - timedelta(days=days)).timestamp() * 1000)
        # baseline all vs deny_skip
        base = simulate(legs, t0=t0, t1=t1, skip=set(), daily=(name == "1y"))
        sk = simulate(legs, t0=t0, t1=t1, skip=skip, daily=(name == "1y"))
        results[name] = {
            "window": {
                "start": datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d"),
                "end": now.strftime("%Y-%m-%d"),
                "days": days,
            },
            "all": {k: v for k, v in base.items() if k != "daily"},
            "deny_skip": {k: v for k, v in sk.items() if k != "daily"},
        }
        lines.append(f"=== {name} {results[name]['window']['start']}→{results[name]['window']['end']} ===")
        lines.append(f"  all        {fmt(base)}")
        lines.append(f"  deny_skip  {fmt(sk)}")
        lines.append("")
        if name == "1y":
            results["1y"]["daily_deny_skip"] = sk.get("daily")

    # dedicated OOS (deny list was fit on prior 6m — this 3m is the intended OOS)
    t0 = int(oos0_start.timestamp() * 1000)
    t1b = int(oos0_end.timestamp() * 1000)
    base = simulate(legs, t0=t0, t1=t1b, skip=set())
    sk = simulate(legs, t0=t0, t1=t1b, skip=skip)
    results["oos_3m"] = {
        "window": {
            "start": oos0_start.strftime("%Y-%m-%d"),
            "end": oos0_end.strftime("%Y-%m-%d"),
            "days": 90,
            "note": "OOS vs deny train window; no look-ahead for this deny list",
        },
        "all": base,
        "deny_skip": sk,
    }
    lines.append(
        f"=== oos_3m {oos0_start.date()}→{oos0_end.date()} "
        f"(deny 训练于 {train0_start.date()}→{train0_end.date()}) ==="
    )
    lines.append(f"  all        {fmt(base)}")
    lines.append(f"  deny_skip  {fmt(sk)}")
    lines.append("")

    # also train window compound (in-sample, for reference only)
    t0 = int(train0_start.timestamp() * 1000)
    t1b = int(train0_end.timestamp() * 1000)
    base = simulate(legs, t0=t0, t1=t1b, skip=set())
    sk = simulate(legs, t0=t0, t1=t1b, skip=skip)
    results["train_6m_insample"] = {
        "window": {
            "start": train0_start.strftime("%Y-%m-%d"),
            "end": train0_end.strftime("%Y-%m-%d"),
            "days": 180,
            "note": "IN-SAMPLE — deny fitted here; do not treat as proof",
        },
        "all": base,
        "deny_skip": sk,
    }
    lines.append(
        f"=== train_6m IN-SAMPLE {train0_start.date()}→{train0_end.date()} (仅参考) ==="
    )
    lines.append(f"  all        {fmt(base)}")
    lines.append(f"  deny_skip  {fmt(sk)}")
    lines.append("")

    oos = results["oos_3m"]["deny_skip"]
    y1 = results["1y"]["deny_skip"]
    lines += [
        "=== 摘要 ===",
        f"OOS 3m deny_skip 复利: end={oos['equity_end']} pnl={oos['pnl']:+.2f} "
        f"DD={oos['dd']}% min={oos['min_eq']}",
        f"近1y deny_skip 复利(含训练窗/有偏差): end={y1['equity_end']} pnl={y1['pnl']:+.2f} "
        f"DD={y1['dd']}% min={y1['min_eq']}",
    ]

    OUT_JSON.write_text(
        json.dumps(
            {"eq0": EQ0, "deny": deny, "deny_meta": deny_meta, "results": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    daily = results["1y"].get("daily_deny_skip") or []
    with OUT_DAILY.open("w", encoding="utf-8") as f:
        f.write("day,pnl,eq_close,n_trade,n_cool_skip\n")
        for r in daily:
            f.write(
                f"{r['day']},{r['pnl']},{r['eq_close']},{r['n_trade']},{r['n_cool_skip']}\n"
            )

    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
